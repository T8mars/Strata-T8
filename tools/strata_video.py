"""Bounded CPU video sampling shared by the portable app and ComfyUI nodes.

No server, torch, subprocess, network, or model dependencies. PyAV is imported
only for file decoding. The manifest keeps source timestamps separate from the
clip clock and records the sampling coverage instead of inventing event times.
"""
from __future__ import annotations

from dataclasses import dataclass
import copy
import math
from pathlib import Path
import time
from typing import Iterable

CONTRACT_VERSION = 1
MAX_FRAMES = 256
MAX_PIXELS = 16_777_216
MAX_RETAINED_BYTES = 256 * 1024**2


class VideoCancelled(RuntimeError):
    pass


class VideoWindowEmpty(ValueError):
    """A successfully decoded window with no presentation frame in its range."""
    def __init__(self, manifest):
        super().__init__('Requested window contains no decodable video frames')
        self.manifest = manifest


@dataclass
class VideoFrame:
    index: int
    timestamp_s: float
    source_timestamp_s: float
    image: object
    timestamp_kind: str = 'pts'
    source_index: int | None = None


@dataclass
class SampledVideo:
    frames: list[VideoFrame]
    manifest: dict


def check_cancel(cancel):
    if cancel is not None:
        stopped = cancel() if callable(cancel) else cancel.is_set()
        if stopped:
            raise VideoCancelled('Video sampling cancelled')


def finite(value, name, *, minimum=0.0, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{name} must be a finite number')
    try:
        value = float(value)
    except OverflowError:
        raise ValueError(f'{name} must be a finite number') from None
    if not math.isfinite(value) or value < minimum or (positive and value <= minimum):
        raise ValueError(f'{name} is outside its allowed range')
    return value


def _integer(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f'{name} must be an integer from {low} to {high}')
    return value


def sampling_schedule(start_s, end_s, sampling_fps=1.0, max_frames=64):
    """Media-relative targets; a hard frame cap spreads samples over the window."""
    start_s = finite(start_s, 'start_s')
    end_s = finite(end_s, 'end_s')
    sampling_fps = finite(sampling_fps, 'sampling_fps', positive=True)
    _integer(max_frames, 'max_frames', 1, MAX_FRAMES)
    if end_s <= start_s or sampling_fps > 120:
        raise ValueError('Sampling requires a nonempty window and fps <= 120')
    wanted = (end_s - start_s) * sampling_fps
    count = max_frames if wanted >= max_frames else max(1, math.ceil(wanted))
    if count == 1:
        return [start_s]
    step = max(1 / sampling_fps, (end_s - start_s) / count)
    return [start_s + i * step for i in range(count)]


def _limits(start_s, end_s, sampling_fps, max_frames, max_pixels, max_duration_s):
    start_s = finite(start_s, 'start_s')
    if end_s is not None:
        end_s = finite(end_s, 'end_s')
        if end_s <= start_s:
            raise ValueError('end_s must be after start_s')
    finite(sampling_fps, 'sampling_fps', positive=True)
    if sampling_fps > 120:
        raise ValueError('sampling_fps must not exceed 120')
    _integer(max_frames, 'max_frames', 1, MAX_FRAMES)
    _integer(max_pixels, 'max_pixels', 1024, MAX_PIXELS)
    finite(max_duration_s, 'max_duration_s', positive=True)
    if max_frames * max_pixels * 3 > MAX_RETAINED_BYTES:
        raise ValueError('Frame/pixel budget exceeds the retained CPU memory limit')
    return start_s, end_s


def bounded_size(width, height, max_pixels=589824):
    """Keep even extreme aspect ratios within the pixel budget after rounding."""
    _integer(max_pixels, 'max_pixels', 1024, MAX_PIXELS)
    _integer(width, 'frame width', 1, MAX_PIXELS)
    _integer(height, 'frame height', 1, MAX_PIXELS)
    if width * height > MAX_PIXELS:
        raise ValueError('Decoded frame exceeds the source pixel limit')
    if width * height > max_pixels:
        ratio = math.sqrt(max_pixels / (width * height))
        width, height = max(1, int(width * ratio)), max(1, int(height * ratio))
        if width * height > max_pixels:
            if width >= height:
                width = max_pixels // height
            else:
                height = max_pixels // width
    return width, height


def bounded_image(image, max_pixels=589824):
    from PIL import Image
    if not isinstance(image, Image.Image) or image.width < 1 or image.height < 1:
        raise ValueError('Expected a nonempty PIL image')
    size = bounded_size(image.width, image.height, max_pixels)
    if size != image.size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    return rgb_image(image).copy()


def rgb_image(image):
    """Use the same white background as single-image vision preparation."""
    from PIL import Image
    if image.mode in ('RGBA', 'LA') or image.mode == 'P' and 'transparency' in image.info:
        image = image.convert('RGBA')
        background = Image.new('RGB', image.size, 'white')
        background.paste(image, mask=image.getchannel('A'))
        return background
    return image.convert('RGB')


def video_duration(container, stream):
    """Duration on the selected stream clock, excluding a Matroska PTS offset."""
    if stream.duration is not None:
        duration = float(stream.duration * stream.time_base)
    elif container.duration is not None:
        duration = float(container.duration / 1_000_000)
        # Matroska Segment/track DURATION denotes its ending timestamp. Other
        # containers (e.g. MP4) expose elapsed duration and must stay unchanged.
        if 'matroska' in container.format.name.split(','):
            origin = float(stream.start_time * stream.time_base) if stream.start_time is not None else 0.0
            tag = stream.metadata.get('DURATION')
            if isinstance(tag, str):
                try:
                    hours, minutes, seconds = tag.split(':')
                    if not hours.isdigit() or not minutes.isdigit():
                        raise ValueError('Invalid track duration')
                    seconds = float(seconds)
                    if not 0 <= int(minutes) < 60 or not 0 <= seconds < 60:
                        raise ValueError('Invalid track duration')
                    ending = int(hours) * 3600 + int(minutes) * 60 + seconds
                    if math.isfinite(ending):
                        duration = ending
                except (ValueError, OverflowError):
                    pass
            duration -= origin
    else:
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def video_color_precheck(stream):
    """PQ/HLG need explicit tone mapping before the RGB24 sampling path."""
    transfer = getattr(getattr(stream, 'codec_context', None), 'color_trc', None)
    if transfer in (16, 18):
        name = 'PQ' if transfer == 16 else 'HLG'
        raise ValueError(f'HDR video ({name}) requires conversion to SDR/sRGB before sampling')


def _bounded_metadata(values, name, cancel):
    """Enforce the metadata limit before consuming an unbounded iterator."""
    result = []
    for value in values:
        check_cancel(cancel)
        if len(result) >= 1_000_000:
            raise ValueError(f'Too many source {name}')
        result.append(value)
    return result


def _manifest(frames, *, duration, origin, start, end, sampling_fps, max_frames,
              max_pixels, source_kind, decoded=0, targets=None, ended=True):
    media_times = [f.source_timestamp_s - origin for f in frames]
    requested = list(targets or [])
    return {
        'contract_version': CONTRACT_VERSION,
        'source': {'kind': source_kind, 'duration_s': duration, 'time_origin_s': origin},
        'frames': [{'index': f.index, 'timestamp_s': f.timestamp_s,
                    'source_timestamp_s': f.source_timestamp_s, 'timestamp_kind': f.timestamp_kind,
                    'source_index': f.source_index, 'width': f.image.width, 'height': f.image.height}
                   for f in frames],
        'sampling': {'start_s': start, 'end_s': end, 'sampling_fps': sampling_fps,
                     'max_frames': max_frames, 'max_pixels': max_pixels,
                     'requested_targets_s': requested, 'decoded_frames': decoded},
        'coverage': {'sample_count': len(frames), 'window_start_s': start, 'window_end_s': end,
                     'first_sample_s': media_times[0] if media_times else None,
                     'last_sample_s': media_times[-1] if media_times else None,
                     'max_sample_gap_s': max((b-a for a, b in zip(media_times, media_times[1:])), default=0.0),
                     'frame_cap_applied': bool(end is not None and
                                              math.ceil((end-start)*sampling_fps) > max_frames),
                     'timestamp_kind': 'pts' if all(f.timestamp_kind == 'pts' for f in frames) else 'estimated',
                     'sampling_completed': bool(media_times and requested and media_times[-1] + 1e-9 >= requested[-1]),
                     'decode_completed': ended,
                     'continuous_observation': False},
    }


def adaptive_targets(sampled, count):
    """Keep time coverage, then spend the remaining budget around pixel changes.

    Pixel differences locate candidate changes, never object identity or motion
    direction. The low-resolution scan and retained frames are both bounded.
    """
    _integer(count, 'adaptive frame budget', 1, MAX_FRAMES)
    frames = sampled.frames
    if len(frames) <= count:
        return [f.source_timestamp_s-sampled.manifest['source']['time_origin_s'] for f in frames]
    baseline = min(count, max(2, math.ceil(count*.65)))
    selected = {round(i*(len(frames)-1)/(baseline-1)) for i in range(baseline)} if baseline>1 else {0}
    scores, previous = [], None
    for index, frame in enumerate(frames):
        image = frame.image.convert('RGB').resize((32,32))
        pixels = image.tobytes()
        hist = image.histogram()
        if previous is not None:
            old_pixels, old_hist = previous
            difference = sum(abs(a-b) for a,b in zip(pixels,old_pixels))/(len(pixels)*255)
            histogram = sum(abs(a-b) for a,b in zip(hist,old_hist))/(32*32*3*2)
            # Scene cuts have a large distribution change; movement need not.
            score = difference + histogram
            if difference >= .025 or histogram >= .08:
                scores.append((score,index))
        previous = pixels,hist
    for _, index in sorted(scores,reverse=True):
        for candidate in (index, index-1):
            if len(selected) == count:
                break
            selected.add(candidate)
        if len(selected) == count:
            break
    # Static scenes still cover the complete selected interval.
    while len(selected) < count:
        candidate = max((i for i in range(len(frames)) if i not in selected),
                        key=lambda i:min(abs(i-j) for j in selected))
        selected.add(candidate)
    origin = sampled.manifest['source']['time_origin_s']
    return [frames[i].source_timestamp_s-origin for i in sorted(selected)]


def sample_video(source, *, start_s=0.0, end_s=None, sampling_fps=1.0,
                 max_frames=64, max_pixels=589824, max_duration_s=3600,
                 max_input_bytes=268435456, max_decoded_frames=180000,
                 timeout_s=120.0, crop=None, cancel=None, sampling_strategy='uniform', target_times=None):
    """Decode a local file/seekable stream on CPU, retaining only bounded samples.

    Network playlists/protocols are deliberately not inputs. Callers download or
    upload to their own bounded private stream before calling this function.
    """
    try:
        import av
    except ImportError as error:
        raise ValueError('Video decoding requires PyAV; install av==15.0.0 in this Python environment') from error
    start_s, end_s = _limits(start_s, end_s, sampling_fps, max_frames, max_pixels, max_duration_s)
    source_mode = sampling_strategy in ('source','source-index')
    if not source_mode and sampling_strategy not in ('uniform','adaptive'):
        raise ValueError('Unknown sampling strategy')
    if source_mode and target_times is not None:
        raise ValueError('Original frame timing cannot use synthetic target times')
    source_times = []
    if sampling_strategy == 'adaptive':
        if target_times is not None:
            raise ValueError('Adaptive sampling computes its own targets')
        begin = time.monotonic()
        try:
            scan = sample_video(source,start_s=start_s,end_s=end_s,sampling_fps=min(8,max(2,sampling_fps*4)),
                                max_frames=256,max_pixels=4096,max_duration_s=max_duration_s,
                                max_input_bytes=max_input_bytes,max_decoded_frames=max_decoded_frames,
                                timeout_s=timeout_s,crop=crop,cancel=cancel)
        except VideoWindowEmpty:
            return sample_video(source,start_s=start_s,end_s=end_s,sampling_fps=sampling_fps,max_frames=max_frames,
                                max_pixels=max_pixels,max_duration_s=max_duration_s,max_input_bytes=max_input_bytes,
                                timeout_s=max(.001,timeout_s-(time.monotonic()-begin)),crop=crop,cancel=cancel)
        end = scan.manifest['sampling']['end_s']
        count = min(max_frames,max(1,math.ceil((end-start_s)*sampling_fps)))
        targets = adaptive_targets(scan,count)
        sampled = sample_video(source,start_s=start_s,end_s=end,sampling_fps=sampling_fps,max_frames=max_frames,
                               max_pixels=max_pixels,max_duration_s=max_duration_s,max_input_bytes=max_input_bytes,
                               max_decoded_frames=max_decoded_frames,timeout_s=max(.001,timeout_s-(time.monotonic()-begin)),
                               crop=crop,cancel=cancel,target_times=targets)
        sampled.manifest['sampling'].update(strategy='adaptive',scan_frames=len(scan.frames),coverage_budget_fraction=.65)
        return sampled
    _integer(max_input_bytes, 'max_input_bytes', 1, 2**31)
    _integer(max_decoded_frames, 'max_decoded_frames', 1, 1_000_000)
    finite(timeout_s, 'timeout_s', positive=True)
    if crop is not None:
        if not isinstance(crop, (tuple, list)) or len(crop) != 4:
            raise ValueError('Video crop requires x, y, width and height')
        crop = tuple(_integer(value, 'crop coordinate', 0 if i < 2 else 1, MAX_PIXELS)
                     for i, value in enumerate(crop))
    check_cancel(cancel)
    if isinstance(source, (str, Path)):
        path = Path(source)
        if '://' in str(source) or not path.is_file():
            raise ValueError('Video source must be a local regular file')
        if path.stat().st_size > max_input_bytes:
            raise ValueError('Video exceeds the input byte limit')
        source = str(path)
    else:
        try:
            old = source.tell()
            source.seek(0, 2)
            size = source.tell()
            source.seek(old)
        except (AttributeError, OSError) as error:
            raise ValueError('Video input must be a bounded seekable stream') from error
        if size > max_input_bytes:
            raise ValueError('Video exceeds the input byte limit')
        source.seek(0)
    deadline = time.monotonic() + timeout_s
    frames, decoded, target_index, last_pts = [], 0, 0, None
    cancel_failure = None
    def poll_cancel():
        nonlocal cancel_failure
        try:
            check_cancel(cancel)
        except BaseException as error:
            cancel_failure = error
            raise
    try:
        with av.open(source, mode='r', timeout=(min(timeout_s, 10), min(timeout_s, 10)),
                     options={'protocol_whitelist': 'file,pipe',
                              'format_whitelist': 'mov,matroska,webm,avi,flv,mpeg,mpegts,ogg,gif'}) as container:
            streams = list(container.streams.video)
            if not streams:
                raise ValueError('Input contains no video stream')
            stream = streams[0]
            video_color_precheck(stream)
            if stream.width * stream.height > MAX_PIXELS:
                raise ValueError('Video dimensions exceed the source pixel limit')
            stream.thread_type = 'NONE'
            origin = float(stream.start_time * stream.time_base) if stream.start_time is not None else 0.0
            duration = video_duration(container, stream)
            stop = min(end_s, duration) if end_s is not None and duration is not None else end_s or duration
            if stop is None and source_mode:
                raise ValueError('Original frames require a known duration or an explicit end time')
            if stop is None:
                stop = start_s + min(max_duration_s, max_frames / sampling_fps)
            if stop <= start_s:
                raise ValueError('Requested window is outside the video')
            if stop - start_s > max_duration_s:
                raise ValueError('Requested video window exceeds the duration limit')
            targets = sampling_schedule(start_s, stop, sampling_fps, max_frames)
            if target_times is not None:
                if not isinstance(target_times,list) or not 1<=len(target_times)<=max_frames:
                    raise ValueError('Invalid explicit sampling targets')
                targets=[finite(t,'sample target') for t in target_times]
                if any(t<start_s or t>=stop for t in targets) or any(a>=b for a,b in zip(targets,targets[1:])):
                    raise ValueError('Explicit targets must be ordered inside the video window')
            rate = float(stream.average_rate) if stream.average_rate else None
            # With no declared origin, decode the first PTS before locating the
            # clip. Resetting origin after a seek would count start_s twice.
            if start_s > 0 and stream.start_time is not None:
                container.seek(int((origin + start_s) * av.time_base), backward=True, any_frame=False)
            ended = False
            for frame in container.decode(stream):
                poll_cancel()
                video_color_precheck(stream)
                if time.monotonic() >= deadline:
                    raise TimeoutError('Video decoding exceeded its time limit')
                decoded += 1
                if decoded > max_decoded_frames:
                    raise ValueError('Video exceeds the decoded frame limit')
                if frame.width * frame.height > MAX_PIXELS:
                    raise ValueError('Decoded frame exceeds the source pixel limit')
                if frame.pts is not None and frame.time_base is not None:
                    pts, kind = float(frame.pts * frame.time_base), 'pts'
                elif rate and start_s == 0 and not source_mode:
                    pts, kind = origin + (decoded - 1) / rate, 'estimated'
                else:
                    raise ValueError('Video frame has no usable timestamp')
                if not math.isfinite(pts):
                    raise ValueError('Video contains a nonfinite timestamp')
                if stream.start_time is None and decoded == 1:
                    origin = pts
                media_time = pts - origin
                # Non-source selection allows 1 ns at the next target (including
                # its start). Use the same tolerance at this exclusive end so
                # a shared PTS never belongs to both windows. Index mode is exact.
                if media_time >= stop or (not source_mode and media_time > start_s and media_time + 1e-9 >= stop):
                    ended = True
                    break
                if last_pts is not None and pts <= last_pts:
                    if source_mode and media_time >= start_s:
                        raise ValueError('Original-frame mode requires strictly increasing source PTS')
                    continue
                last_pts = pts
                if source_mode:
                    if media_time < start_s:continue
                    source_times.append(media_time)
                    if len(source_times)>max_frames*512:raise ValueError('Original-frame range exceeds 512 windows; select a shorter time range')
                    if len(source_times)>max_frames:
                        if sampling_strategy=='source-index':continue  # only retain pixels of the first window
                        raise ValueError('Original-frame window exceeds frame budget; request a source index first')
                elif media_time + 1e-9 < targets[target_index]:
                    continue
                # to_image() returns RGB and drops alpha even for BGRA/FFV1.
                # Keep alpha until bounded_image composites onto white.
                if (frame.format.name == 'pal8'
                        or any(component.is_alpha for component in frame.format.components)):
                    from PIL import Image
                    image = Image.fromarray(frame.to_ndarray(format='rgba'))
                else:
                    image = frame.to_image()
                poll_cancel()
                rotation = float(getattr(frame, 'rotation', 0) or stream.metadata.get('rotate', 0) or 0)
                if not math.isfinite(rotation):
                    raise ValueError('Video rotation must be finite')
                if crop is not None and abs(rotation / 90 - round(rotation / 90)) > 1e-6:
                    raise ValueError('Cropped video requires a right-angle display rotation')
                if rotation:
                    image = image.rotate(rotation, expand=True)
                if crop is not None:
                    x, y, width, height = crop
                    if x + width > image.width or y + height > image.height:
                        raise ValueError('Video crop exceeds its displayed frame dimensions')
                    image = image.crop((x, y, x + width, y + height))
                image = bounded_image(image, max_pixels)
                poll_cancel()
                if time.monotonic() >= deadline:
                    raise TimeoutError('Video decoding exceeded its time limit')
                # The target tolerance can admit a boundary PTS slightly below
                # start_s after subtracting a nonzero container origin.
                frames.append(VideoFrame(len(frames), max(0.0, media_time - start_s), pts, image, kind))
                if source_mode:continue
                while target_index < len(targets) and targets[target_index] <= media_time + 1e-9:
                    target_index += 1
                if target_index == len(targets):
                    # All requested samples exist, but we did not decode the
                    # unsampled tail. Do not label that as a complete decode.
                    ended = False
                    break
            else:
                ended = True
            if not frames:
                poll_cancel()
                if time.monotonic() >= deadline:
                    raise TimeoutError('Video decoding exceeded its time limit')
                raise VideoWindowEmpty(_manifest([], duration=duration, origin=origin, start=start_s,
                    end=stop, sampling_fps=sampling_fps, max_frames=max_frames, max_pixels=max_pixels,
                    source_kind='video', decoded=decoded, targets=targets, ended=ended))
            poll_cancel()
            if time.monotonic() >= deadline:
                raise TimeoutError('Video decoding exceeded its time limit')
            if source_mode:
                boundaries=[start_s]+[(source_times[i-1]+source_times[i])/2 for i in range(max_frames,len(source_times),max_frames)]+[stop]
                win_end=boundaries[1]
                manifest=_manifest(frames,duration=duration,origin=origin,start=start_s,end=win_end,
                    sampling_fps=sampling_fps,max_frames=max_frames,max_pixels=max_pixels,source_kind='video',
                    decoded=decoded,targets=source_times[:max_frames],ended=ended)
                manifest['sampling']['sampling_strategy']='source'
                manifest['coverage']['frame_cap_applied']=False
                manifest['source']['indexed_window_edges_s']=boundaries
                manifest['source']['indexed_frame_count']=len(source_times)
                manifest['source']['indexed_window_frame_counts']=[
                    min(max_frames, len(source_times)-i) for i in range(0,len(source_times),max_frames)]
                return SampledVideo(frames,manifest)
            return SampledVideo(frames, _manifest(frames, duration=duration, origin=origin, start=start_s,
                end=stop, sampling_fps=sampling_fps, max_frames=max_frames, max_pixels=max_pixels,
                source_kind='video', decoded=decoded, targets=targets, ended=ended))
    except (VideoCancelled, ValueError, TimeoutError):
        raise
    except (av.FFmpegError, OSError) as error:
        if error is cancel_failure:
            raise
        raise ValueError(f'Video could not be decoded: {error}') from error


def sample_images(images: Iterable, *, fps=1.0, timestamps=None, source_duration_s=None,
                  time_origin_s=0.0, source_indices=None, preselected=False, start_s=0.0,
                  end_s=None, sampling_fps=1.0, max_frames=64, max_pixels=589824,
                  max_duration_s=3600, cancel=None):
    """Adapt CPU frames; preselected callers supply the full source duration.

    timestamps are media-relative source seconds; time_origin_s maps those
    onto the source container clock. A caller may select tensor indices before
    converting to PIL, preventing conversion of an entire IMAGE batch.
    """
    start_s, end_s = _limits(start_s, end_s, sampling_fps, max_frames, max_pixels, max_duration_s)
    check_cancel(cancel)
    fps = finite(fps, 'fps', positive=True)
    origin = finite(time_origin_s, 'time_origin_s', minimum=-1e12)
    if source_duration_s is not None:
        source_duration_s = finite(source_duration_s, 'source_duration_s', positive=True)
    if timestamps is not None:
        timestamps = _bounded_metadata(timestamps, 'timestamps', cancel)
        timestamps = [finite(t, 'timestamp') for t in timestamps]
        if any(b <= a for a, b in zip(timestamps, timestamps[1:])):
            raise ValueError('Source timestamps must be strictly increasing')
    if source_indices is not None:
        source_indices = _bounded_metadata(source_indices, 'indices', cancel)
        for index in source_indices:
            _integer(index, 'source index', 0, 1_000_000)
        if any(b <= a for a, b in zip(source_indices, source_indices[1:])):
            raise ValueError('Source indices must be strictly increasing')
        if timestamps is not None and len(source_indices) != len(timestamps):
            raise ValueError('Source index/timestamp counts do not match')
    if preselected and (timestamps is None or source_duration_s is None):
        raise ValueError('Preselected frames require timestamps and full source duration')
    input_count = len(images) if hasattr(images, '__len__') else None
    if input_count is not None:
        if timestamps is not None and len(timestamps) != input_count:
            raise ValueError('Image/timestamp counts do not match')
        if source_indices is not None and len(source_indices) != input_count:
            raise ValueError('Image/source index counts do not match')
        if source_duration_s is None and input_count:
            source_duration_s = input_count/fps if timestamps is None else timestamps[-1] + 1/fps
    stop = min(end_s, source_duration_s) if end_s is not None and source_duration_s is not None else end_s or source_duration_s
    if stop is None and hasattr(images, '__len__'):
        stop = len(images) / fps if timestamps is None else (timestamps[-1] + 1/fps if timestamps else 0)
    if stop is None:
        raise ValueError('Streaming images require an explicit source duration or end_s')
    if stop <= start_s or stop - start_s > max_duration_s:
        raise ValueError('Requested image window is empty or exceeds duration limit')
    targets = sampling_schedule(start_s, stop, sampling_fps, max_frames)
    result, target_index, read, ended = [], 0, 0, False
    for i, image in enumerate(images):
        check_cancel(cancel)
        read += 1
        if read > (max_frames if preselected else 180000):
            raise ValueError('Image input exceeds its frame limit')
        if timestamps is not None and i >= len(timestamps):
            raise ValueError('Image/timestamp counts do not match')
        if source_indices is not None and i >= len(source_indices):
            raise ValueError('Image/source index counts do not match')
        media_time = timestamps[i] if timestamps is not None else i/fps
        start_tolerance = 4*max(math.ulp(media_time), math.ulp(start_s))
        stop_tolerance = 4*max(math.ulp(media_time), math.ulp(stop))
        if media_time < start_s - start_tolerance or media_time >= stop - stop_tolerance:
            continue
        if not preselected and media_time + 1e-9 < targets[target_index]:
            continue
        source_index = source_indices[i] if source_indices is not None else i
        result.append(VideoFrame(len(result), max(0.0, media_time-start_s), origin+media_time,
                                 bounded_image(image, max_pixels), 'pts' if timestamps is not None else 'estimated', source_index))
        check_cancel(cancel)
        if preselected:
            continue
        while target_index < len(targets) and targets[target_index] <= media_time + 1e-9:
            target_index += 1
        if target_index == len(targets):
            break
    else:
        ended = True
    if (preselected or ended) and timestamps is not None and read != len(timestamps):
        raise ValueError('Image/timestamp counts do not match')
    if (preselected or ended) and source_indices is not None and read != len(source_indices):
        raise ValueError('Image/source index counts do not match')
    check_cancel(cancel)
    if not result:
        error = VideoWindowEmpty(_manifest([], duration=source_duration_s or stop, origin=origin,
            start=start_s, end=stop, sampling_fps=sampling_fps, max_frames=max_frames,
            max_pixels=max_pixels, source_kind='images', decoded=read, targets=targets, ended=ended))
        error.args = ('Image window contains no sampled frames',)
        raise error
    return SampledVideo(result, _manifest(result, duration=source_duration_s or stop, origin=origin,
        start=start_s, end=stop, sampling_fps=sampling_fps, max_frames=max_frames,
        max_pixels=max_pixels, source_kind='images', decoded=read, targets=targets,
        ended=ended or (input_count is not None and read == input_count)))


def validate_manifest(manifest, frame_count=None):
    if (not isinstance(manifest, dict) or type(manifest.get('contract_version')) is not int
            or manifest['contract_version'] != CONTRACT_VERSION):
        raise ValueError('Unsupported video manifest contract')
    result = copy.deepcopy(manifest)
    source, frames = result.get('source'), result.get('frames')
    if not isinstance(source, dict) or not isinstance(frames, list) or not 1 <= len(frames) <= MAX_FRAMES:
        raise ValueError('Video manifest needs a source and bounded frame list')
    if frame_count is not None:
        _integer(frame_count, 'expected frame count', 1, MAX_FRAMES)
        if len(frames) != frame_count:
            raise ValueError('Manifest/image frame counts do not match')
    origin = finite(source.get('time_origin_s', 0), 'source origin', minimum=-1e12)
    duration = source.get('duration_s')
    if duration is not None:
        finite(duration, 'source duration', positive=True)
    sampling = result.get('sampling')
    if not isinstance(sampling, dict):
        raise ValueError('Video manifest needs sampling metadata')
    start = finite(sampling.get('start_s', 0), 'start_s')
    end = finite(sampling.get('end_s'), 'end_s')
    rate = finite(sampling.get('sampling_fps'), 'sampling_fps', positive=True)
    cap = _integer(sampling.get('max_frames'), 'max_frames', 1, MAX_FRAMES)
    pixels = _integer(sampling.get('max_pixels'), 'max_pixels', 1024, MAX_PIXELS)
    if rate > 120 or len(frames) > cap or cap * pixels * 3 > MAX_RETAINED_BYTES:
        raise ValueError('Video manifest exceeds its sampling budget')
    if end <= start or end-start > 3600 or (duration is not None and end > duration + 1e-6):
        raise ValueError('Video sampling window exceeds its source duration')
    input_count = source.get('input_frame_count')
    if input_count is not None:
        _integer(input_count, 'input frame count', 1, 1_000_001)
    previous, indices, mapping_previous = -math.inf, set(), {}
    for item in frames:
        if not isinstance(item, dict):
            raise ValueError('Video frame metadata must be an object')
        idx = _integer(item.get('index'), 'frame index', 0, MAX_FRAMES-1)
        width = _integer(item.get('width'), 'frame width', 1, MAX_PIXELS)
        height = _integer(item.get('height'), 'frame height', 1, MAX_PIXELS)
        if width * height > pixels:
            raise ValueError('Video manifest frame exceeds its pixel budget')
        relative = finite(item.get('timestamp_s'), 'clip timestamp')
        pts = finite(item.get('source_timestamp_s'), 'source timestamp', minimum=-1e12)
        if idx in indices or pts <= previous or abs((pts-origin-start)-relative) > 1e-5:
            raise ValueError('Video frame indices/times are inconsistent')
        if relative >= end-start + 1e-6:
            raise ValueError('Video frame lies outside its sampling window')
        indices.add(idx)
        previous = pts
        for field in ('source_index', 'input_frame_index'):
            value = item.get(field)
            if value is None:
                continue
            _integer(value, field, 0, 1_000_000)
            if value <= mapping_previous.get(field, -1) or (input_count is not None and value >= input_count):
                raise ValueError('Video source frame mapping is inconsistent')
            mapping_previous[field] = value
        if (item.get('source_index') is not None and item.get('input_frame_index') is not None
                and item['source_index'] != item['input_frame_index']):
            raise ValueError('Video source frame mapping is inconsistent')
    coverage = result.get('coverage')
    if coverage is not None:
        if not isinstance(coverage, dict):
            raise ValueError('Video coverage must be an object')
        times = [item['source_timestamp_s'] - origin for item in frames]
        numeric = {'window_start_s': start, 'window_end_s': end,
                   'first_sample_s': times[0], 'last_sample_s': times[-1],
                   'max_sample_gap_s': max((b-a for a,b in zip(times,times[1:])), default=0.0)}
        for field, expected in numeric.items():
            if field in coverage:
                value = finite(coverage[field], 'coverage '+field)
                if not math.isclose(value, expected, rel_tol=0, abs_tol=1e-5):
                    raise ValueError('Video coverage does not match its sampled frames or window')
        if 'sample_count' in coverage:
            _integer(coverage['sample_count'], 'coverage sample_count', 1, MAX_FRAMES)
            if coverage['sample_count'] != len(frames):
                raise ValueError('Video coverage count does not match its sampled frames')
        is_original = sampling.get('sampling_strategy') in ('source','source-index')
        for field, expected in (('continuous_observation', False),
                                ('frame_cap_applied', not is_original and math.ceil((end-start)*rate) > cap)):
            if field in coverage and (type(coverage[field]) is not bool or coverage[field] is not expected):
                raise ValueError('Video coverage '+field+' is inconsistent')
        for field in ('decode_completed', 'sampling_completed'):
            if field in coverage and type(coverage[field]) is not bool:
                raise ValueError('Video coverage '+field+' must be boolean')
    return result
