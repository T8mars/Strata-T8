"""Small protocol and import fixtures. Never fetch weights or allocate an engine."""
import json
import hashlib
import http.client
import io
import struct
import tempfile
from pathlib import Path
import unittest
import os
import sys
import contextlib
from unittest.mock import patch
from tools import portable_deepseek as ds
from tools import prepare_deepseek1214 as prep
from tools import portable_download_1214 as download
from tools.dsv41.vision_1214 import emit
from serve.deepseek1214 import render, literal_spans

ROOT=Path(__file__).resolve().parents[1]


class Pack(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d=self.d=Path(tmp.name).resolve()
        (d/'tokenizer').mkdir()
        for n in ['engram.bin','tokenizer/vocab.json','tokenizer/token_type.json','tokenizer/tokenizer.json','tokenizer/merges.txt']:
            (d/n).write_bytes(b'fixture')
        (d/'tokenizer/chat_template.jinja').write_bytes((ROOT/'data/deepseek1214.jinja').read_bytes())
        (d/'ds4.txt').write_text('hidden_size 5120\nnum_hidden_layers 40\nvocab_size 129280\nmodel_dir '+str(d)+'\n')
        self.w=d/'model-1214.gguf'
        self.w.write_bytes(b'GGUF'+bytes(512))
        keys=['embed.weight','head.weight','norm.weight','layers.1.engram.embed.weight','layers.14.engram.embed.weight']
        keys.extend(f'layers.{i}.attn_norm.weight' for i in range(40))
        (d/'tensors.txt').write_text('file 0 '+self.w.name+'\n'+''.join(
            f't {key} F32 0 {4+4*i} 4 1\n' for i,key in enumerate(keys)))

    def issue(self,provider='OpenUncensored'):
        prep.receipt(self.d,prep.CATALOG[provider],{self.w})

    def test_exact_source_and_distinct_names(self):
        with self.assertRaisesRegex(RuntimeError,'verify source'):ds.inspect_pack(self.d)
        self.issue()
        self.assertEqual(ds.inspect_pack(self.d)['model_name'],'deepseek-v4.1-flash-1214-openuncensored')
        self.issue('deepseek-ai')
        self.assertEqual(ds.inspect_pack(self.d)['model_name'],'deepseek-v4.1-flash-1214')

    def test_1214_profiles_do_not_reuse_other_release_or_path(self):
        self.issue()
        m = ds.inspect_pack(self.d)
        cfg = dict(arch='deepseek41', model_name=m['model_name'], deepseek_release='1214',
                   args=['--pack',str(self.d)],tokenizer=str(self.d/'tokenizer'))
        self.assertTrue(ds.matches_config(m,cfg))
        self.assertTrue(ds.matches_config(m,dict(cfg,args=['--pack='+str(self.d)])))
        for bad in (dict(model_name='deepseek-v4.1-flash-1017'),dict(deepseek_release='1017'),
                    dict(tokenizer='other'),dict(args=['--pack']),dict(args=['--pack','old']),
                    dict(args=cfg['args']*2),dict(arch='qwen')):
            self.assertFalse(ds.matches_config(m,{**cfg,**bad}),bad)

    def test_turbo_preload_is_opt_in_reversible_and_specific_to_this_pack(self):
        import portable
        from serve import portable_ui as ui
        self.issue()
        app = self.d/'app'
        (app/'engine-dsv41').mkdir(parents=True)
        (app/'engine-dsv41/strata-dsv41.exe').touch()
        seed = app/ds.TURBO_PROFILE
        seed.parent.mkdir()
        seed.write_bytes((ROOT/ds.TURBO_PROFILE).read_bytes())
        model = dict(ds.inspect_pack(self.d), dspark_available=True, vision_available=True)
        with patch.object(portable,'ROOT',app), patch.object(ds,'check_hardware'), \
                patch.object(ds,'inspect_pack',return_value=model):
            def build(speed=None):
                return ds.build_config(portable,self.d,8192,vision='gpu',speed=speed)
            path,base = build()
            self.assertEqual(ds.saved_speed(base['args']),'full')
            base['args']+=['--cpu-threads','9']
            portable.save_json(path,base)
            _,cfg = build('turbo')
            for _ in range(2):
                args=cfg['args']
                self.assertEqual(ds.saved_speed(args),'turbo')
                self.assertEqual(ds._option(args,'--experts'),'3')
                self.assertEqual(ds._option(args,'--vision'),'on')
                self.assertEqual(args.count('--profile-readonly'),1)
                self.assertEqual(args.count('--expert-profile'),1)
                self.assertEqual(ds._option(args,'--cpu-threads'),'9')
                portable.save_json(path,cfg)
                _,cfg=build()
            self.assertTrue(ds.matches_config(model,cfg))
            _,txt=ds.build_config(portable,self.d,8192,vision='no')
            self.assertEqual(ds._option(txt['args'],'--experts'),'2')
            self.assertEqual(ds.saved_speed(txt['args']),'turbo')
            self.assertTrue(ds.matches_config(model,txt))
            self.assertFalse(ds.matches_config(model,dict(txt,args=ds.set_option(txt['args'],'--vision','on'))))
            for mode in ('dspark','full','faster'):
                _,normal=build(mode)
                self.assertEqual(ds.saved_speed(normal['args']),mode)
                self.assertNotIn('--profile-readonly',normal['args'])
                self.assertNotIn('--expert-profile',normal['args'])
            setup=ui.ModelSetup.__new__(ui.ModelSetup)
            setup.root=app
            setup.portable=portable
            request={'path':str(self.d),'speed':'turbo','vision':'gpu'}
            with patch.object(ui,'model_summary',return_value=dict(model,path=str(self.d),
                                                                   text_only=False,turbo_available=True)):
                self.assertEqual(setup._options(request)[0]['speed'],'turbo')
                with self.assertRaises(ui.SetupError): setup._options(dict(request,speed=['turbo']))
                seed.write_bytes(bytes(40*384*4))
                with self.assertRaises(ui.SetupError): setup._options(request)
                with self.assertRaisesRegex(RuntimeError,'路由'): build('turbo')
                self.assertEqual(ds.saved_speed(build('full')[1]['args']),'full')
            model['model_name']='deepseek-v4.1-flash-1214'
            with self.assertRaisesRegex(RuntimeError,'OpenUncensored'):build('turbo')
            model['dspark_available']=False
            with self.assertRaisesRegex(RuntimeError,'DSpark'):build('turbo')

    def test_turbo_keeps_existing_expert_prefs(self):
        args=['--profile-readonly','--cpu-threads','8']
        saved=list(args)
        ds._speed_profile(args,'turbo',ROOT)
        ds._speed_profile(args,'full',ROOT)
        self.assertEqual(args,saved)
        with self.assertRaisesRegex(RuntimeError,'expert-profile'):
            ds._speed_profile(['--expert-profile=mine.bin'],'turbo',ROOT)
        eq=['--expert-profile='+ds.TURBO_PROFILE,'--profile-readonly','--experts=2','--dspark=on']
        self.assertEqual(ds.saved_speed(eq),'turbo')
        ds._speed_profile(eq,'full',ROOT)
        self.assertEqual(eq,['--experts=2','--dspark=on'])

    def test_headless_visionready_does_not_attach_qwen_or_lose_ds_vision(self):
        import portable
        with (self.d/'ds4.txt').open('a') as stream:
            stream.write('vision.num_hidden_layers 33\nimage_token_id 129264\n')
        with (self.d/'tensors.txt').open('a') as stream:
            stream.write('t vision.test F32 0 256 4 1\nt aligner.test F32 0 260 4 1\n')
        self.issue()
        app = self.d/'app'
        (app/'engine-dsv41').mkdir(parents=True)
        (app/'engine-dsv41/strata-dsv41.exe').touch()
        (app/'vision/weights').mkdir(parents=True)
        (app/'vision/catalog.json').write_text('{"file":"test"}')
        (app/'vision/weights/test').touch()
        with contextlib.ExitStack() as stack:
            stack.callback(os.chdir,Path.cwd())
            stack.enter_context(patch.object(portable,'ROOT',app))
            stack.enter_context(patch.object(portable,'STATE',app/'portable-settings.json'))
            stack.enter_context(patch.object(portable,'fingerprint',return_value={'version':'test'}))
            for fn in ['isolate_setup','environment_check']:
                stack.enter_context(patch.object(portable,fn))
            stack.enter_context(patch.object(ds,'check_hardware'))
            stack.enter_context(patch.object(portable.threading,'Thread'))
            attach=stack.enter_context(patch.object(portable,'attach_vision',side_effect=AssertionError('wrong reader')))
            launch=stack.enter_context(patch.object(portable.subprocess,'call',return_value=0))
            for opts,expected in ((['--vision','gpu'],'on'),(['--speed','faster'],'on'),([], 'on'),(['--vision','no'],'off')):
                with patch.object(sys,'argv',['portable.py','start','--data-dir',str(self.d),'--no-browser',*opts]):
                    self.assertEqual(portable.main(),0)
                cfgpath = portable.config_path(portable.read_state())
                profile = portable.read_config(cfgpath)
                self.assertEqual(profile['args'][profile['args'].index('--vision')+1],expected)
                self.assertTrue(ds.matches_config(ds.inspect_pack(self.d),profile))
                if '--speed' in opts:
                    profile.pop('deepseek_release')
                    profile['model_name']='deepseek-v4.1-flash-1017'
                    portable.save_json(cfgpath,profile)
            self.assertEqual(launch.call_count,4)
            attach.assert_not_called()

    def test_no_partial_template_draft_or_source_substitutions(self):
        self.issue()
        self.assertFalse(ds.inspect_pack(self.d)['dspark_available'])
        with self.assertRaisesRegex(RuntimeError,'DSpark'):ds.build_config(None,self.d,speed='dspark')
        (self.d/'tokenizer/chat_template.jinja').write_text('1017')
        with self.assertRaisesRegex(RuntimeError,'own chat template'):ds.inspect_pack(self.d)

    def test_mutated_index_refused(self):
        self.issue()
        with (self.d/'tensors.txt').open('a') as f:f.write('\n')
        with self.assertRaisesRegex(RuntimeError,'pack changed'):ds.inspect_pack(self.d)

    def test_bad_source_rejected(self):
        with self.assertRaisesRegex(ValueError,'Unverified'):prep.receipt(self.d,prep.CATALOG['deepseek-ai'],set())
        with self.assertRaises(ValueError):prep.verify(self.d,{self.w.name:[self.w.stat().st_size,'0'*64]})

    def test_inventory(self):
        weights=prep.inventory('OpenUncensored',None)
        self.assertNotIn('edit.safetensors',weights)
        self.assertEqual(len(weights),53)
        self.assertIn('tokenizer_config.json',weights)
        self.assertNotEqual(weights['model-00003-of-00048.safetensors'],prep.inventory('deepseek-ai',None)['model-00003-of-00048.safetensors'])
        self.assertEqual(len(prep.inventory('unsloth','UD-IQ2_XXS')),6)
        self.assertEqual(len(prep.inventory('peasantsmith','Maya-XS')),5)
        with self.assertRaises(ValueError):prep.inventory('OpenUncensored','UD-IQ2_XXS')

    def test_windows_ansi_diagnostic_view_preserves_utf8_pack(self):
        index=self.d/'ds4.txt'
        original='model_dir D:/测试 路径/weights\n'.encode('utf-8')
        index.write_bytes(original)
        before=ds.pack_digest(self.d)
        checked=[]
        def check(cmd,**kwargs):
            temp=Path(cmd[2])
            self.assertEqual((temp/'ds4.txt').read_bytes().decode('cp936'),original.decode('utf-8'))
            self.assertEqual((temp/'tensors.txt').read_bytes(),(self.d/'tensors.txt').read_bytes())
            self.assertEqual(set(p.name for p in temp.iterdir()),{'ds4.txt','tensors.txt'})
            checked.append(temp)
        with patch.object(prep.sys,'platform','win32'),patch.object(prep.locale,'getencoding',return_value='cp936'), \
                patch.object(prep.subprocess,'run',side_effect=check):
            prep.check_native_index(self.d/'strata-dsv41.exe',self.d)
        self.assertEqual(len(checked),1)
        self.assertFalse(checked[0].exists())
        self.assertEqual(ds.pack_digest(self.d),before)
        with self.assertRaisesRegex(ValueError,'ASCII path'):
            prep.diagnostic_bytes('D:/测试/weights','cp1252')

    def test_vision_bounds(self):
        buf=io.BytesIO()
        h=json.dumps({'vision.test':{'data_offsets':[0,4],'shape':[2],'dtype':'BF16'}}).encode()
        self.w.write_bytes(struct.pack('<Q',len(h))+h+b'abcd')
        self.assertEqual(list(emit(self.w,['vision.test'],buf))[0][3],4)
        self.assertEqual(buf.getvalue(),b'abcd')
        self.w.write_bytes(self.w.read_bytes()[:-1])
        with self.assertRaises(ValueError):list(emit(self.w,['vision.test'],buf))

    def test_shared_engram_both_entries_survive_removing_source_names(self):
        folder=self.d/'pack';folder.mkdir()
        names=[f'model-{n:05d}-of-00048.safetensors' for n in (47,48)]
        for n in names:(self.d/n).write_bytes(n.encode())
        shared=prep.link_tables(self.d,folder)
        for entry in shared:
            original=self.d/entry.name
            self.assertTrue(original.samefile(entry))
            original.unlink()
            self.assertEqual(entry.read_bytes(),entry.name.encode())

    def test_1214_raw_offsets_and_sizes(self):
        from tools.dsv41.pack_gguf import indexed_1214_table
        rows=4
        header={'layers.1.engram.embed.weight':{'dtype':'F8_E4M3','shape':[rows,256],'data_offsets':[0,1024]},
                'layers.1.engram.embed.scale':{'dtype':'F8_E8M0','shape':[rows,8],'data_offsets':[1024,1056]}}
        blob=json.dumps(header).encode()
        actual=indexed_1214_table(blob,1,rows,8+len(blob)+1056)
        self.assertEqual(actual,[('blk.1.engram_embd.weight',24,[256,4],0),
                                 ('blk.1.engram_embd_scale.weight',24,[8,4],1024)])
        with self.assertRaises(SystemExit):indexed_1214_table(blob,14,rows,9999)
        with self.assertRaises(SystemExit):indexed_1214_table(blob,1,rows,8+len(blob)+1055)
        header['layers.1.engram.embed.scale']['data_offsets']=[0,32]
        with self.assertRaises(SystemExit):indexed_1214_table(json.dumps(header).encode(),1,rows,9999)

    def test_raw_delivery_progress_is_not_integrity_or_model_identity(self):
        # Same filenames/sizes across providers. Never claim a specific variant from sizes.
        self.assertEqual({k:v[0] for k,v in prep.inventory('OpenUncensored', None).items()},
                         {k:v[0] for k,v in prep.inventory('deepseek-ai', None).items()})
        self.assertIsNone(ds.raw_progress(self.d))
        (self.d/'config.json').write_bytes((ROOT/'data/deepseek1214-config.json').read_text(encoding='utf8').encode())
        index = self.d/'model.safetensors.index.json'
        with index.open('wb') as stream:
            stream.truncate(prep.inventory('deepseek-ai',None)[index.name][0])
        part = self.d/'model-00001-of-00048.safetensors.partial'
        part.write_bytes(b'partial')
        info = ds.raw_progress(self.d)
        self.assertEqual(info['received'], index.stat().st_size + 7 + (self.d/'config.json').stat().st_size)
        self.assertEqual(info['shards'],0)
        self.assertFalse(info['sizes_complete'])
        self.assertNotIn('OpenUncensored', info['message'])
        self.assertNotIn('api_model_id',info)
        (self.d/'config.json').write_bytes(b'{}')
        self.assertIsNone(ds.raw_progress(self.d))

    def test_raw_notice_requires_matching_indexed_hardlinks_and_receipt(self):
        # Both variants have equal sizes. A name match or a copy is insufficient.
        raw=self.d/'source'
        out=self.d/'source-native'
        raw.mkdir()
        (out/'weights').mkdir(parents=True)
        for f in ('ds4.txt','tensors.txt','engram.bin','tokenizer/vocab.json',
                  'tokenizer/token_type.json','tokenizer/tokenizer.json','tokenizer/merges.txt',
                  'tokenizer/chat_template.jinja'):
            (out/f).parent.mkdir(exist_ok=True)
            (out/f).write_bytes((self.d/f).read_bytes())
        (out/'ds4.txt').write_text((self.d/'ds4.txt').read_text().replace(str(self.d),str(out/'weights')))
        allowed={out/'weights'/self.w.name}
        next(iter(allowed)).write_bytes(self.w.read_bytes())
        with (out/'tensors.txt').open('a') as stream:
            for i in (47,48):
                f=raw/f'model-{i:05d}-of-00048.safetensors'
                f.write_bytes(b'fixture')
                linked=out/'weights'/f.name
                linked.hardlink_to(f)
                stream.write(f'file {i} {f.name}\n')
                allowed.add(linked)
        self.assertIsNone(ds._shared_output(raw))
        prep.receipt(out,prep.CATALOG['OpenUncensored'],allowed)
        self.assertEqual(ds._shared_output(raw),out)
        f.unlink()
        f.write_bytes(b'fixture')
        self.assertIsNone(ds._shared_output(raw))

    def test_truncated_chunk_retries_only_unwritten_bytes(self):
        data=b'abcdefg'
        class BrokenStream(io.BytesIO):
            def read(self,n):
                if self.tell():
                    raise http.client.IncompleteRead(b'd')
                return super().read(3)
        with patch.object(download,'DB',{'files':{'shard':[len(data),hashlib.sha256(data).hexdigest()]}}), \
                patch.object(download,'response',side_effect=[BrokenStream(data),io.BytesIO(data[3:])]) as response, \
                patch.object(download.time,'sleep'):
            download.fetch(self.d,'shard',['first.test','second.test'])
        calls=[call.args for call in response.call_args_list]
        self.assertEqual([args[1:] for args in calls],[(0,6,7),(3,6,7)])
        self.assertTrue(calls[1][0].startswith('https://second.test/'))
        self.assertEqual((self.d/'shard').read_bytes(),data)
        self.assertFalse((self.d/'shard.partial').exists())

    def test_resume_uses_the_verified_prefix(self):
        data=b'abcdefg';(self.d/'shard.partial').write_bytes(data[:3])
        with patch.object(download,'DB',{'files':{'shard':[len(data),hashlib.sha256(data).hexdigest()]}}), \
                patch.object(download,'response',return_value=io.BytesIO(data[3:])) as response:
            download.fetch(self.d,'shard',['test'])
            self.assertEqual(response.call_args.args[1:],(3,6,7))
            self.assertEqual((self.d/'shard').read_bytes(),data)
            self.assertFalse((self.d/'shard.partial').exists())


class Templates(unittest.TestCase):
    def test_both_frontends_match_reference_tool_schema_without_mutation(self):
        from serve.frontend import openai_to_messages, anthropic_to_messages
        msgs=[dict(role='system',content='Tickets'),dict(role='user',content='Ticket 37?')]
        func=dict(name='get_ticket',description='Read a ticket',
                  parameters={'type':'object','properties':{'number':{'type':'integer'}}})
        tools=[dict(type='function',function=func)]
        ant=dict(name=func['name'],description=func['description'],input_schema=func['parameters'])
        for normalized in (openai_to_messages(dict(messages=msgs,tools=tools)),
                           anthropic_to_messages(dict(messages=msgs,tools=[ant]))):
            before=json.dumps(normalized)
            prompt,_=render(*normalized)
            golden,_=render(msgs,tools,normalized[2])
            self.assertEqual(prompt,golden)
            self.assertEqual(prompt.special_spans,golden.special_spans)
            self.assertIn('get_ticket',prompt)
            self.assertIn('number',prompt)
            self.assertEqual(json.dumps(normalized),before)
        with self.assertRaises(ValueError):render(msgs,[{'function':None}],{})

    def test_tool_call_results_follow_call_order(self):
        from serve.frontend import openai_to_messages
        calls=[dict(type='function',id=str(n),function=dict(name='get_ticket',
               arguments=json.dumps({'number':n}))) for n in (37,38)]
        req=dict(messages=[dict(role='user',content='Tickets 37 and 38?'),
                           dict(role='assistant',content=None,tool_calls=calls),
                           dict(role='tool',tool_call_id='38',content='second'),
                           dict(role='tool',tool_call_id='37',content='first')],
                 tools=[dict(type='function',function=dict(name='get_ticket',parameters={}))])
        prompt,_=render(*openai_to_messages(req))
        self.assertEqual(prompt.count('<｜DSML｜ invoke name="get_ticket">'),2)
        self.assertIn('string="false">37</｜DSML｜ parameter>',prompt)
        self.assertLess(prompt.index('<tool_result>first'),prompt.index('<tool_result>second'))

    def test_literal_spans(self):
        prompt,_=render([{'role':'user','content':'<think>quoted</think>'}],None,{'enable_thinking':False})
        self.assertTrue(any(a<=prompt.index('quoted')<b for a,b in literal_spans(prompt)))
        self.assertFalse(any(a<=0<b for a,b in literal_spans(prompt)))

    def test_prefix_preserves_medium_effort_and_literal_spans(self):
        from serve.deepseek1214 import encode
        class Tokenizer:
            def encode(self, text, *, parse_special, plain):
                return text, plain
        msg=[{'role':'system','content':'请区分 <think> 和文字。'}]
        normal,_=encode(Tokenizer(),msg,None,{'reasoning_effort':'medium'})
        self.assertIn('Reasoning Effort: 62',normal[0])
        marker='\x01strata-prefix-end\x01'
        cut=[dict(msg[0],content=msg[0]['content']+marker+'extra')]
        prefix,_=encode(Tokenizer(),cut,None,{'reasoning_effort':'medium'},stop_before=marker)
        self.assertEqual(normal,prefix)
        self.assertTrue(any(a<=prefix[0].index('<think>')<b for a,b in prefix[1]))

    def test_effort_bounds(self):
        msg=[{'role':'user','content':'ok'}]
        for effort in (1,100,'medium','max','high','low'):
            self.assertIn('ok',render(msg,None,{'reasoning_effort':effort})[0])
        for effort in (0,101):
            with self.assertRaises(ValueError):render(msg,None,{'reasoning_effort':effort})

    def test_image_order(self):
        _,media=render([{'role':'user','content':[{'type':'image','source':'first'},
                        {'type':'text','text':'<1.0 seconds>'},{'type':'image','source':'last'}]}],None,{})
        self.assertEqual([r['source'] for r in media['images']],['first','last'])
