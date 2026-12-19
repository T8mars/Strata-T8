"""Functional tests for subtitle offsets and optional ASR cache recovery."""
import io
import unittest
from unittest import mock

from serve.asr import contract
from serve.test_asr import SpeechHTTP
from serve.test_asr_lifecycle import OwnedWorker


class CacheRecovery(unittest.TestCase):
    setUp = OwnedWorker.setUp
    write_worker = OwnedWorker.write_worker
    complete_worker = OwnedWorker.complete_worker

    def test_locked_cache_write_keeps_completed_dialogue(self):
        from serve.asr import manager
        self.complete_worker()
        original = manager.atomic_json
        def deny(path, data, **kwargs):
            if path.parent.name == '.asr-cache':
                raise PermissionError('cache temporarily locked')
            return original(path, data, **kwargs)
        with mock.patch.object(manager, 'atomic_json', side_effect=deny):
            result = self.manager.transcribe(io.BytesIO(b'cache-test'))
        self.assertEqual(result['cues'][0]['text'], 'hello')
        self.assertFalse(result['cache_hit'])
        self.assertEqual(self.manager.progress()['phase'], 'completed')
        self.assertFalse(list((self.root/'.asr-cache').glob('*.json')))
        fresh = self.manager.transcribe(io.BytesIO(b'cache-test'))
        self.assertFalse(fresh['cache_hit'])
        with mock.patch('subprocess.Popen', side_effect=AssertionError('must use the recovered cache')):
            self.assertTrue(self.manager.transcribe(io.BytesIO(b'cache-test'))['cache_hit'])

    def test_unavailable_cache_directory_does_not_prevent_transcription(self):
        unrelated = self.root/'.asr-cache'
        unrelated.write_text('leave this file unchanged', encoding='utf-8')
        self.complete_worker()
        result = self.manager.transcribe(io.BytesIO(b'cache-directory-test'))
        self.assertEqual(result['cues'][0]['text'], 'hello')
        self.assertEqual(self.manager.progress()['phase'], 'completed')
        self.assertEqual(unrelated.read_text(encoding='utf-8'), 'leave this file unchanged')


class SubtitleWindowHTTP(unittest.TestCase):
    setUp = SpeechHTTP.setUp
    tearDown = SpeechHTTP.tearDown
    request = SpeechHTTP.request

    def test_json_subtitles_shift_once_and_keep_their_timeline(self):
        import json
        text = json.dumps(dict(contract_version=1, status='complete', timeline='selected_window',
                               cues=[dict(id='one', start_s=1, end_s=2, text='hello')]))
        for offset, expected in ((0,(1,2)), (10,(11,12)), (-1.5,(0,.5))):
            with self.subTest(offset=offset):
                result = self.request('/v1/asr/transcript/parse', {'text':text,'origin_s':offset})
                self.assertEqual(result['timeline'], 'selected_window')
                self.assertEqual([(c['start_s'], c['end_s']) for c in result['cues']], [expected])
                if offset < 0:
                    self.assertEqual(result['time_correction'], {'clipped_cues':1, 'dropped_cues':0})
                    self.assertTrue(result['requires_review'])
                else:
                    self.assertNotIn('time_correction', result)

    def test_positive_subtitle_offset_keeps_earlier_cues_and_clips_last_cue(self):
        body = {'text': '1\n00:00:00,000 --> 00:00:01,000\nfirst\n\n'
               '2\n23:59:58,500 --> 23:59:59,800\ncrosses\n\n'
               '3\n23:59:59,900 --> 24:00:00,000\noutside', 'origin_s':.5}
        result = self.request('/v1/asr/transcript/parse', body)
        self.assertEqual([(cue['text'],cue['start_s'],cue['end_s']) for cue in result['cues']],
                         [('first',.5,1.5),('crosses',86399,86400)])
        self.assertEqual(result['time_correction'], {'clipped_cues':1,'dropped_cues':1})
        self.assertTrue(result['requires_review'])
        self.assertFalse(hasattr(self.service,'asr_manager'))

    def test_negative_confucius_offset_keeps_overlap_instead_of_rejecting_all(self):
        import json
        text = {'status':'finalized','text':'outside crosses retained','audio_samples_16k':48000,
                'segments':[
                    {'segment_id':1,'start_sample':0,'end_sample':4000,'text':'outside'},
                    {'segment_id':2,'start_sample':4000,'end_sample':16000,'text':'crosses'},
                    {'segment_id':3,'start_sample':16000,'end_sample':32000,'text':'retained'},
                ]}
        result = self.request('/v1/asr/transcript/parse', {'text':json.dumps(text),'origin_s':-.5})
        self.assertEqual([(cue['id'],cue['start_s'],cue['end_s']) for cue in result['cues']],
                         [('speech-2',0,.5),('speech-3',.5,1.5)])
        self.assertEqual(result['time_correction'], {'clipped_cues':1,'dropped_cues':1})
        self.assertTrue(result['requires_review'])

    def test_offset_drops_all_dialogue_consistently(self):
        text = '1\n00:00:00,000 --> 00:00:01,000\nhello'
        original = contract.subtitle_text(text)
        shifted = contract.shift_timeline(original, -2)
        self.assertEqual(shifted['status'], 'no_speech')
        self.assertEqual(shifted['status'], contract.subtitle_text(text, offset_s=-2)['status'])
        self.assertEqual(shifted['time_correction']['dropped_cues'], 1)
        self.assertTrue(shifted['requires_review'])
        self.assertEqual(original['status'], 'complete')
        self.assertEqual(contract.shift_timeline(dict(original, status='partial'), -2)['status'], 'partial')

    def test_subtitle_cues_require_separator_without_rejecting_literal_arrows(self):
        for first, second in (
                ('1\n00:00:01,000 --> 00:00:02,000', '2\n00:00:04,000 --> 00:00:05,000'),
                ('WEBVTT\n\n00:01.000 --> 00:02.000', '00:04.000 --> 00:05.000 align:start')):
            with self.subTest(second=second):
                text = first + '\nA --> B\n' + second + '\nsecond'
                with self.assertRaisesRegex(ValueError, 'blank line'):
                    contract.subtitle_text(text)
                result = contract.subtitle_text(text.replace(second, '\n' + second))
                self.assertEqual([(c['start_s'], c['text']) for c in result['cues']],
                                 [(1, 'A --> B'), (4, 'second')])

    def test_offset_does_not_hide_reversed_subtitle_timestamps(self):
        reversed_cue = '00:00:02,000 --> 00:00:01,000\nreversed'
        with self.assertRaisesRegex(ValueError,'ordered, nonempty'):
            contract.subtitle_text(reversed_cue, offset_s=-5)

    def test_valid_unshifted_webvtt_keeps_original_status_and_ids(self):
        text = 'WEBVTT\n\nNOTE source\nMetadata only.\n\n00:01.000 --> 00:03.000 align:start\n字幕\n'
        result = self.request('/v1/asr/transcript/parse', {'text':text,'timeline':'selected_window'})
        self.assertEqual(result['status'],'complete')
        self.assertNotIn('time_correction',result)
        self.assertEqual(contract.relevant(result,11,12,selected_start_s=10)['cues'][0]['id'],'subtitle-0')



class DelayedAudio(unittest.TestCase):
    def _video(self):
        from fractions import Fraction
        import av
        import numpy as np
        out=io.BytesIO()
        with av.open(out,'w',format='matroska') as container:
            video=container.add_stream('ffv1',rate=8)
            video.width=16; video.height=16; video.pix_fmt='yuv420p'
            audio=container.add_stream('pcm_s16le',rate=16000); audio.layout='mono'
            packets=[]
            for i in range(32):
                frame=av.VideoFrame.from_ndarray(np.zeros((16,16,3),np.uint8),format='rgb24')
                frame.pts=i; frame.time_base=Fraction(1,8)
                packets.extend(video.encode(frame))
            packets.extend(video.encode())
            sound=av.AudioFrame.from_ndarray(np.full((1,16000),10000,np.int16),format='s16',layout='mono')
            sound.sample_rate=16000; sound.pts=32000; sound.time_base=Fraction(1,16000)
            packets.extend(audio.encode(sound)); packets.extend(audio.encode())
            for packet in sorted(packets,key=lambda x:x.dts*x.time_base):container.mux(packet)
        out.seek(0)
        return out

    def test_real_video_before_delayed_track_returns_zero_coverage_instead_of_error(self):
        from serve.media_jobs import extract_audio
        with self._video() as source:
            result = extract_audio(source,start_s=0,end_s=.5)
        self.assertEqual((result['status'],len(result['pcm'])),('silence',8000))
        self.assertEqual((result['audio_covered_samples'],result['gap_samples']),(0,8000))

    def test_real_video_inside_and_after_delayed_track_keep_input_clock(self):
        from serve.asr.media import extract
        cases=((2.25,2.5,'ready',4000),(3.25,3.5,'silence',0))
        for start,end,status,covered in cases:
            with self.subTest(start=start), self._video() as source:
                data=extract(source,start_s=start,end_s=end)
                self.assertEqual((data['window_start_s'],data['window_end_s']),(start,end))
                self.assertEqual((data['status'],data['audio_covered_samples']),(status,covered))

    def test_real_delayed_mono_track_rejects_right_channel_even_before_audio(self):
        from serve.asr.media import extract
        with self._video() as source, self.assertRaisesRegex(ValueError,'right audio channel'):
            extract(source,start_s=0,end_s=.5,channel='right')
