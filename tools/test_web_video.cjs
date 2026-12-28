// Offline browser logic checks; no live model, browser state or GPU access.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const V = require('../serve/web/video-analysis.js');
const S = require('../serve/web/speech-analysis.js');
const test = require('node:test');
const source = fs.readFileSync(path.join(__dirname, '../serve/web/app.js'), 'utf8');
function sample(segment, duration = 12, mode = 'native') {
  const count = Math.min(segment.max_frames, Math.ceil((segment.end_s - segment.start_s) * segment.sampling_fps - 1e-9));
  const frames = Array.from({length:count}, (_, i) => ({index:i, timestamp_s:i / segment.sampling_fps,
    source_timestamp_s:5 + segment.start_s + i / segment.sampling_fps, source:'data:image/png;base64,fixture'}));
  return {part:{type:'strata_video', mode, frames, metadata:{time_origin_s:5 + segment.start_s}},
    manifest:{source:{duration_s:duration, time_origin_s:5}, sampling:{start_s:segment.start_s,end_s:segment.end_s,
      max_frames:segment.max_frames,sampling_fps:segment.sampling_fps}, coverage:{sample_count:count}}};
}
function element(value = '') {
  return {get value() { return String(this._value ?? value); }, set value(v) { this._value = v; },
    hidden:false, disabled:false, textContent:'', dataset:{}, options:[], children:[], checked:false, remove(){},
    classList:{toggle(){}, add(){}, remove(){}}, setAttribute(){}, removeAttribute(key){delete this[key];}, focus(){this.focused=true;}, select(){this.selected=true;}, reportValidity(){return true;},
    querySelectorAll(selector){const found=[];for(const child of this.children){if(selector.startsWith('.') && (child.className||'').split(' ').includes(selector.slice(1)))found.push(child);found.push(...child.querySelectorAll(selector));}return found;},
    querySelector(selector){return this.querySelectorAll(selector)[0]||null;}, replaceChildren(){this.children=[];}, append(...v){this.children.push(...v);}};
}
function videoPage() {
  const fields = Object.fromEntries(Object.entries({'video-max-frames':8,'video-fps':1,'video-start':0,
    'video-duration':'','video-processing':'single','video-mode':'native',
    'video-asr-enabled':'','video-timed-transcript':''}).map(([k,v]) => [k,element(v)]));
  const calls = [], saved = {}, notices = [];
  const context = vm.createContext({StrataVideoAnalysis:V, StrataSpeech:S, AbortController, DOMException, console, setTimeout, clearTimeout,
    health:{images:true}, attachments:[], headers:()=>({}), toast:(...args)=>notices.push(args),
    store:{get:(k,d)=>d, set:(k,v)=>saved[k]=v},
    $:id=>fields[id] || (fields[id]=element()), renderAttachments(){},
    FileReader:class {readAsDataURL(){this.result='data:video/mp4;base64,fixture'; queueMicrotask(()=>this.onload());} abort(){}},
    fetch:async (url, options) => {
      const body = options.body ? JSON.parse(options.body) : null; calls.push({url,body});
      if(url==='v1/asr/capabilities')return {ok:true,json:async()=>({supported:true})};
      if(url==='v1/asr/status')return {ok:true,json:async()=>({phase:'completed'})};
      if(['v1/video/transcribe','v1/asr/transcript/parse'].includes(url))return {ok:true,json:async()=>({
        contract_version:1,timeline:'input',status:'complete',cues:[{id:'u1',start_s:1,end_s:2,text:'向右移动'}]})};
      if (url === 'v1/video/sample') {
        const segment = {...body, start_s:body.start_s || 0, end_s:Math.min(body.end_s ?? 12,12)};
        return {ok:true,json:async()=>sample(segment,12,body.mode)};
      }
      return {ok:true,json:async()=>({choices:[{finish_reason:'stop',message:{content:'动作证据'}}]})};
    },
  });
  // send() now uses the model-card sampling helper as well as the T8 video helpers.
  vm.runInContext(source.slice(source.indexOf('const DEFAULTS ='), source.indexOf('let settings =')), context);
  vm.runInContext(source.slice(source.indexOf('let videoFrameLimit ='), source.indexOf('function isTextFile(')), context);
  return {context, fields, calls, saved, notices, run:code=>vm.runInContext(code,context)};
}
function reusableVideoPage() {
  const ui=videoPage(), retained=[];
  ui.fields['video-source-reuse']=element();ui.fields['video-source-reuse'].checked=true;
  ui.context.StrataVideoTasks={token:()=> 'a'.repeat(64),call:async(path,value,_headers,signal)=>{
    retained.push({path,value,signal});return path==='v1/video/sources'?{id:'created-source'}:{deleted:true};
  }};
  const original=ui.context.fetch;
  ui.context.fetch=async(url,options)=>url==='v1/video/capabilities'?
    {ok:true,json:async()=>({source_handles:true})}:original(url,options);
  return {...ui,retained};
}

test('native single sample obeys the server segment budget but preserves the requested frame setting',async()=>{
  const ui=videoPage();
  ui.run('videoSegmentLimit=4');
  ui.fields['video-max-frames'].value='64';
  await ui.run("addVideo({name:'small-context.mp4',size:100})");
  assert.equal(ui.calls.find(c=>c.url==='v1/video/sample').body.max_frames,4);
  assert.equal(Number(ui.fields['video-max-frames'].value),64);
  assert.equal(ui.saved.video_sampling.ui_max_frames,64);
  ui.fields['video-mode'].value='frames';
  assert.equal(ui.run('videoSamplingOptions().max_frames'),64);
});

test('long valid dialogue is split into bounded groups without dropping text or fabricating timestamps',()=>{
  const text='例句“引号”\\尾😀'.repeat(1000);
  const value={contract_version:1,timeline:'input',status:'complete',cues:[
    {id:'speech-long',text,start_s:1.25,end_s:7.125,timing_method:'provided_subtitle',requires_review:true}]};
  const groups=S.groups(value,900,0,10);
  assert.ok(groups.length>1);
  assert.ok(groups.every(group=>group.length<=900));
  const parts=groups.flatMap(group=>group.split('\n').map(JSON.parse));
  assert.ok(parts.every((part,i)=>part.id==='speech-long' && part.start_s===1.25 && part.end_s===7.125 &&
    part.fragment_index===i+1 && part.fragment_count===parts.length && part.requires_review===true));
  assert.equal(parts.map(part=>part.text).join(''),text);
  assert.ok(S.evidence(value,0,10).length<4700);
  assert.match(S.evidence(value,0,10),/节选/);
});

test('a clipped observation retries once with its original frames and output token limit',async()=>{
  const ui=videoPage(),requests=[];
  ui.fields['video-processing'].value='segmented';ui.fields['video-duration'].value='2';
  await ui.run("addVideo({name:'needs-retry.mp4',size:100})");
  const original=ui.context.fetch;
  let alwaysClipped=false;
  ui.context.fetch=async(url,options)=>{
    if(url!=='v1/chat/completions')return original(url,options);
    requests.push(JSON.parse(options.body));
    return {ok:true,json:async()=>({choices:[{finish_reason:requests.length===1 || alwaysClipped ? 'length':'stop',message:{content:'观察到的画面'}}]})};
  };
  const analyze=()=>ui.run("analyzeVideoSegments(attachments[0],'分析',{},new AbortController().signal,()=>{})");
  const outcome=await analyze();
  assert.equal(outcome.coverage.analysis_completed,true);
  assert.equal(requests.length,2);
  assert.equal(requests[0].max_tokens,requests[1].max_tokens);
  assert.deepEqual(requests[0].messages[0].content.at(-1),requests[1].messages[0].content.at(-1));
  alwaysClipped=true;requests.length=0;
  await assert.rejects(analyze(),/文字输出达到长度限制/);
  assert.equal(requests.length,2);
});
test('failed sampling deletes only the newly uploaded reusable source',async()=>{
  const ui=reusableVideoPage(), original=ui.context.fetch;
  ui.context.fetch=async(url,options)=>url==='v1/video/sample'?
    {ok:false,json:async()=>({error:{message:'fixture decode failed'}})}:original(url,options);
  await ui.run("addVideo({name:'broken.mp4',size:100})");
  assert.equal(ui.run('attachments.length'),0);
  assert.match(ui.run('videoUploadError'),/fixture decode failed/);
  assert.deepEqual(ui.retained.map(c=>c.path),['v1/video/sources','v1/video/sources/delete']);
  assert.equal(ui.retained[1].value.source_id,'created-source');
});
test('cancelled sampling also releases its newly uploaded source',async()=>{
  const ui=reusableVideoPage(), original=ui.context.fetch;
  ui.context.fetch=async(url,options)=>{
    if(url==='v1/video/sample'){
      ui.run('attachments[0].controller.abort()');
      throw new DOMException('Cancelled','AbortError');
    }
    return original(url,options);
  };
  await ui.run("addVideo({name:'clip.mp4',size:100})");
  assert.equal(ui.run('attachments.length'),0);
  assert.deepEqual(ui.retained.map(c=>c.path),['v1/video/sources','v1/video/sources/delete']);
  assert.notEqual(ui.retained[0].signal,ui.retained[1].signal);
  assert.equal(ui.retained[0].signal.aborted,true);
  assert.equal(ui.retained[1].signal.aborted,false);
});
test('a stalled cleanup is independently cancelled without hiding the sampling error',async()=>{
  const ui=reusableVideoPage(), original=ui.context.fetch, call=ui.context.StrataVideoTasks.call;
  ui.context.fetch=async(url,options)=>url==='v1/video/sample'?
    {ok:false,json:async()=>({error:{message:'original decode failure'}})}:original(url,options);
  ui.context.setTimeout=callback=>{queueMicrotask(callback);return 1;};
  ui.context.clearTimeout=()=>{};
  ui.context.StrataVideoTasks.call=async(path,value,headers,signal)=>{
    if(path==='v1/video/sources/delete')return new Promise((_resolve,reject)=>
      signal.addEventListener('abort',()=>reject(new DOMException('Cleanup deadline','AbortError')),{once:true}));
    return call(path,value,headers,signal);
  };
  await ui.run("addVideo({name:'broken.mp4',size:100})");
  assert.match(ui.run('videoUploadError'),/original decode failure/);
  assert.equal(ui.run('attachments.length'),0);
});
test('failed resampling preserves the previous attachment and its reused source',async()=>{
  const ui=reusableVideoPage();
  await ui.run("addVideo({name:'clip.mp4',size:100})");
  const old=ui.run('attachments[0]');
  ui.context.fetch=async()=>({ok:false,json:async()=>({error:{message:'fixture retry failed'}})});
  await ui.run('addVideo(attachments[0].file,attachments[0])');
  assert.equal(ui.run('attachments[0]'),old);
  assert.deepEqual(ui.retained.map(c=>c.path),['v1/video/sources']);
});
test('changing mode on an empty first segmented window does not dereference its absent part',()=>{
  const ui=videoPage();
  ui.context.attachments=[{kind:'video',part:null,plan:{segments:[]}}];
  ui.fields['video-mode'].addEventListener=(_event,callback)=>callback();
  assert.doesNotThrow(()=>vm.runInContext(source.slice(source.indexOf("$('video-mode').addEventListener"),
    source.indexOf('function addFiles(')),ui.context));
});
test('12 seconds at 24 fps plans 288 frames across 18 requests, without a 64-frame total cap', () => {
  const p = V.plan({source:{duration_s:12}}, {max_frames:16,sampling_fps:24});
  assert.equal(p.estimated_frames,288); assert.equal(p.segments.length,18);
  assert.equal(p.segments.at(-1).end_s,12);
  assert.throws(()=>V.plan({source:{duration_s:null}}, {max_frames:16,sampling_fps:24}));
  assert.throws(()=>V.plan({source:{duration_s:3600}}, {max_frames:16,sampling_fps:120}), /512/);
});
test('fractional windows and shorter files clamp the plan to actual duration', () => {
  const p = V.plan({source:{duration_s:2.1}}, {start_s:1.3,end_s:11.3,max_frames:16,sampling_fps:24});
  assert.equal(p.end_s,2.1); assert.equal(p.estimated_frames,20); assert.equal(p.segments.length,2);
  assert.equal(p.segments.at(-1).end_s,2.1);
});
test('sequential analysis observes all 288 frames and reports actual source-clock coverage', async () => {
  const p = V.plan({source:{duration_s:12}}, {max_frames:16,sampling_fps:24});
  const order = [], updates = [];
  const result = await V.run({plan:p,first:sample(p.segments[0]),
    sample:async s=>{order.push(`sample${s.index}`);return sample(s);},
    observe:async (r,s,previous)=>{order.push(`observe${s.index}`); if (s.index) assert.equal(previous.text,`N${s.index-1}`); return `N${s.index}`;},
    merge:async()=>{throw Error('Small notes require no merge');},progress:p=>updates.push(p)});
  assert.equal(order[0],'observe0'); assert.deepEqual(order.slice(1,3),['sample1','observe1']);
  assert.equal(result.coverage.sample_count,288); assert.equal(result.coverage.analysis_completed,true);
  assert.ok(Math.abs(result.coverage.max_sample_gap_s - 1/24)<1e-7);
  assert.equal(result.coverage.first_sample_s,0); assert.ok(result.coverage.last_sample_s>11.95);
  assert.match(result.evidence,/N17/); assert.equal(updates.at(-1).completed,18);
});
test('cancellation and sampling failure preserve partial completion without processing later segments', async () => {
  const p = V.plan({source:{duration_s:12}}, {max_frames:16,sampling_fps:24});
  for (const cancel of [true,false]) {
    const controller = new AbortController(); let latest, samples=0;
    await assert.rejects(V.run({plan:p,first:sample(p.segments[0]),signal:controller.signal,
      sample:async s=>{samples++; if (!cancel && s.index===2) throw Error('decode failed'); return sample(s);},
      observe:async()=> 'observed',merge:async()=> 'merged',progress:state=>{latest=state; if(cancel && state.completed===2)controller.abort();}}), cancel ? {name:'AbortError'} : /decode failed/);
    assert.equal(latest.coverage.sample_count,32); assert.equal(latest.completed,2);
    assert.equal(latest.coverage.analysis_completed,false); assert.equal(samples,cancel ? 1 : 2);
  }
});
test('hierarchical merge consumes every segment without exceeding its text budget', async () => {
  const p = V.plan({source:{duration_s:12}}, {max_frames:16,sampling_fps:24}); let merges=0;
  const result = await V.run({plan:p, first:sample(p.segments[0]),sample:async s=>sample(s),
    observe:async(r,s)=>`NOTE_${s.index} `+'x'.repeat(1400), merge:async records=>{merges++; assert.ok(records.length<=6000); return [...records.matchAll(/NOTE_\d+/g)].map(m=>m[0]).join(' ');}});
  assert.ok(merges>1); for (let i=0;i<18;i++) assert.ok(result.evidence.includes(`NOTE_${i}`));
  assert.equal(result.notes.length,18); assert.ok(result.evidence.length<=6000);
});
test('mismatched samples cannot be labelled as completing the selected window', async () => {
  const p=V.plan({source:{duration_s:12}},{max_frames:16,sampling_fps:24});
  const wrong=sample({...p.segments[0],end_s:1});
  await assert.rejects(V.run({plan:p,first:wrong, sample:async()=>wrong,observe:async()=> 'evidence'}), /分段计划不一致/);
});
test('CPU pixel measurements constrain color and region geometry only on qualified uniform frames',()=>{
  function pixels(center){
    const out=new Uint8ClampedArray(128*72*4);
    for(let y=0;y<72;y++)for(let x=0;x<128;x++){
      const i=(y*128+x)*4;out[i]=220;out[i+3]=255;
      if((x-center)**2+(y-36)**2<=64)out[i]=out[i+1]=out[i+2]=255;
    }return out;
  }
  const a=V.pixelMeasurements(pixels(20),128,72),b=V.pixelMeasurements(pixels(100),128,72);
  assert.deepEqual(a.dominant_uniform_rgb,[220,0,0]);
  assert.ok(a.foreground_region_center_xy[0]<b.foreground_region_center_xy[0]);
  assert.equal(a.foreground_region_center_xy[1],b.foreground_region_center_xy[1]);
  const texture=new Uint8ClampedArray(128*72*4);
  for(let i=0;i<128*72;i++){texture[i*4]=(i*37)%256;texture[i*4+1]=(i*71)%256;texture[i*4+2]=(i*103)%256;texture[i*4+3]=255;}
  assert.deepEqual(V.pixelMeasurements(texture,128,72),{});
});
test('browser bitmap measurement reaches the actual observation and closes every bitmap',async()=>{
  const pixels=new Uint8ClampedArray(16*16*4);
  for(let i=0;i<256;i++){pixels[i*4]=220;pixels[i*4+3]=255;}
  let closed=0;
  const context=vm.createContext({module:{exports:{}},AbortController,DOMException,
    fetch:async()=>({blob:async()=>({})}),
    createImageBitmap:async()=>({width:16,height:16,close(){closed++;}}),
    OffscreenCanvas:class {getContext(){return {drawImage(){},getImageData(){return {data:pixels};}};}}});
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../serve/web/video-analysis.js'),'utf8'),context);
  const browser=context.module.exports,p=browser.plan({source:{duration_s:1}},{max_frames:2,sampling_fps:4});
  await browser.run({plan:p,first:sample(p.segments[0],1),sample:async s=>sample(s,1),
    observe:async sampled=>{assert.equal(sampled.pixel_measurements.length,2);assert.equal(JSON.stringify(sampled.pixel_measurements[0].pixel_measurements.dominant_uniform_rgb),'[220,0,0]');return 'observed';},
    merge:async()=> 'summary'});
  assert.equal(closed,4);
});
test('UI defaults retain the original 8 frames / 1 fps single request', () => {
  const ui=videoPage(); assert.equal(JSON.stringify(ui.run('videoSamplingOptions()')),JSON.stringify({max_frames:8,sampling_fps:1}));
  const html=fs.readFileSync(path.join(__dirname,'../serve/web/index.html'),'utf8');
  assert.match(html,/<details><summary>视频分析设置<\/summary>/);
  assert.ok(!html.includes('id="video-end"')); assert.ok(html.includes('id="video-duration"'));
});
test('entering 10 seconds at 24 fps calculates 240 frames and uploads only the first bounded segment', async () => {
  const ui=videoPage(); ui.fields['video-duration'].value=10; ui.fields['video-fps'].value=24;
  ui.fields['video-duration'].onchange();
  assert.equal(ui.run('videoSamplingOptions().end_s'),10); assert.equal(ui.run('videoSamplingOptions().segmented'),true);
  await ui.run('addVideo({name:"clip.mp4",size:1000})');
  assert.equal(ui.calls.length,1); assert.equal(ui.calls[0].body.max_frames,16); assert.equal(ui.calls[0].body.end_s,16/24);
  assert.equal(ui.run('attachments[0].plan.estimated_frames'),240); assert.equal(ui.run('attachments[0].plan.segments.length'),15);
  const result=await ui.run('analyzeVideoSegments(attachments[0],"分析动作",{model:"fixture"},new AbortController().signal,()=>{})');
  assert.equal(result.coverage.sample_count,240);
  assert.equal(ui.calls.filter(c=>c.url==='v1/chat/completions').length,15);
  assert.ok(ui.calls.filter(c=>c.url==='v1/video/sample').every(c=>c.body.max_frames===16));
});
test('invalid upload displays a persistent error, and resampling replaces the existing attachment', async () => {
  const ui=videoPage(); ui.fields['video-fps'].value=0;
  await ui.run('addVideo({name:"clip.mp4",size:1000})'); assert.equal(ui.calls.length,0);
  assert.match(ui.run('videoUploadError'),/FPS/);
  ui.fields['video-fps'].value=24; ui.fields['video-fps'].onchange();
  await ui.run('addVideo({name:"clip.mp4",size:1000})'); assert.equal(ui.run('videoUploadError'),'');
  ui.fields['video-duration'].value=10; ui.fields['video-duration'].onchange();
  await ui.run('addVideo(attachments[0].file, attachments[0])');
  assert.equal(ui.run('attachments.length'),1); assert.equal(ui.run('attachments[0].plan.estimated_frames'),240);
});
function installChat(ui) {
  Object.assign(ui.context,{messages:[],busy:null,pending:null,panel:null,clearUndo(){},paintLive(){},renderUndoBar(){},syncActions(){},syncChatTools(){},t8Text:zh=>zh,
    tr:(_key,fallback)=>typeof fallback==='string'?fallback:'',settings:{thinking:'none',temperature:0.6,top_p:0.95,top_k:20},
    mcpInfo:{tools:0},projectionLoaded:()=>false,renderChat(){},updateAssistant(){},scrollDown(){},autosize(){},
    requestAnimationFrame:()=>0,cancelAnimationFrame(){},performance,fmt:n=>String(n)});
  ui.fields.chat=element(); ui.fields.chat.lastElementChild={}; ui.fields.input=element('分析动作');
  const original=ui.context.fetch;
  ui.context.fetch=async(url,options)=>{
    const body=JSON.parse(options.body);
    if(!body.stream)return original(url,options);
    ui.calls.push({url,body}); let done=false;
    return {ok:true,body:{getReader:()=>({read:async()=>{
      if(done)return {done:true}; done=true;
      return {done:false,value:new TextEncoder().encode('data: '+JSON.stringify({choices:[{delta:{content:'最终视频分析'}}]})+'\n\ndata: [DONE]\n\n')};
    }})}};
  };
  ui.context.TextDecoder=TextDecoder;
  ui.run(source.slice(source.indexOf('function apiMessages()'),source.indexOf('$("composer").onsubmit')));
  ui.run(source.slice(source.indexOf('function fileBlock(f)'),source.indexOf('function renderAttachments()')));
  const history=require('../serve/web/history.js');
  ui.context.saveChat=()=>ui.context.store.set('chat',history.cleanMessages(ui.context.messages));
}

test('multi-chat storage keeps video evidence and plans without storing original video bytes',()=>{
  const history=require('../serve/web/history.js');
  const video={kind:'video',name:'clip.mp4',file:{name:'clip.mp4'},encoded:'large-data',part:{type:'video'},
    manifest:{source:{duration_s:12}},plan:{segments:[{start_s:0,end_s:12}]},analysis:{coverage:{sample_count:288}},save_progress:true};
  const message={role:'user',text:'analyze',videos:[video],videoEvidence:'timed observations'};
  const stored=history.cleanMessages([message])[0];
  assert.equal(stored.videoEvidence,'timed observations');
  assert.deepEqual(stored.videos[0].plan,video.plan);
  for(const field of ['file','encoded','part'])assert.equal(stored.videos[0][field],undefined);
  assert.equal(history.draftOf(message).videos.length,1);
  assert.equal(history.draftOf(message).lost,0);
  assert.equal(history.draftOf(stored).lost,1);
});

test('DeepSeek own vision is explicit and switching back restores Qwen vision choices',()=>{
  const ui=setupPage();
  ui.nodes.vision.options=[{value:'gpu',disabled:false},{value:'cpu',disabled:false}];
  ui.run("applyModelCapabilities({family:'deepseek41',vision_available:true,text_only:false})");
  assert.equal(ui.nodes.vision.value,'no');
  assert.equal(ui.nodes.vision.options[0].disabled,false);
  assert.equal(ui.nodes.vision.options[1].disabled,true);
  ui.nodes.vision.value='gpu';
  ui.run("applyModelCapabilities({family:'deepseek41',vision_available:true,text_only:false})");
  assert.equal(ui.nodes.vision.value,'gpu');
  ui.run("applyModelCapabilities({family:'qwen'})");
  assert.equal(ui.nodes.vision.options[1].disabled,false);
});
test('real chat send path analyzes 240 frames then streams a text-only summary and saves no video payload',async()=>{
  const ui=videoPage(); ui.fields['video-duration'].value=10;ui.fields['video-fps'].value=24;ui.fields['video-fps'].onchange();
  await ui.run('addVideo({name:"clip.mp4",size:1000})'); installChat(ui);
  await ui.run('send()');
  assert.equal(ui.run('messages[1].text'),'最终视频分析'); assert.equal(ui.run('busy'),null);
  assert.equal(ui.run('messages[0].videos[0].analysis.coverage.sample_count'),240);
  const summary=ui.calls.find(c=>c.body.stream);
  assert.ok(summary); assert.ok(summary.body.messages.every(m=>typeof m.content==='string'));
  assert.match(summary.body.messages[0].content,/已分析 240 帧/);
  assert.equal(ui.run('messages[0].videos[0].encoded'),undefined);
  const stored=JSON.stringify(ui.saved.chat);assert.ok(!stored.includes('data:image'));assert.ok(!stored.includes('fixture'));
});
test('a failed video upload blocks sending an ordinary text request against old chat images',async()=>{
  const ui=videoPage();installChat(ui);ui.run("videoUploadError='视频上传失败';");await ui.run('send()');
  assert.equal(ui.calls.length,0);assert.equal(ui.run('messages.length'),0);
});

function setupPage(legacy=false, invalid=false, family='qwen') {
  const nodes={}, calls=[], navigations=[], current={configured:true,running:true,chat_url:'http://127.0.0.1:8080/',model:{path:'E:\\old'},job:{state:'ready',message:'ready'},
    defaults:{path:'E:\\old',port:8080,context:32768,backend:'cuda',vision:'gpu',native_video:true},vision_available:true,folder_picker:true};
  const get=id=>nodes[id] || (nodes[id]=element());
  get('vision').options=[];
  const context=vm.createContext({console,URL,URLSearchParams,setTimeout,clearTimeout,AbortController,Date,crypto:require('node:crypto').webcrypto,
    document:{getElementById:get,querySelector:()=>({content:'fixture-token'}),createElement:()=>element()},
    location:{search:''},window:{location:{assign(url){navigations.push(url);}}},
    fetch:async (url,options)=>{
      const body=options.body ? JSON.parse(options.body):null; calls.push({url,body});
      if(url==='/api/models') return {ok:true,json:async()=>({models:[{path:'E:\\old',label:'Old',api_model_id:'configured-old-id'},{path:'E:\\new',label:'New',api_model_id:'configured-new-id'}]})};
      if(url==='/api/check') return {ok:!invalid,json:async()=>invalid ? {error:'模型目录不完整'} : {model:{path:body.path,family}}};
      if(url==='/api/import') {
        if(invalid)return {ok:false,json:async()=>({error:'模型目录不完整'})};
        if(legacy&&current.running)return {ok:false,json:async()=>({error:'请先停止当前服务，再更换模型。'})};
        current.running=true; current.model={path:body.path}; current.job={state:'starting',message:'switching'};
      }
      if(url==='/api/stop'){current.running=false;current.job={state:'idle',message:'stopped'};}
      return {ok:true,json:async()=>current};
    }});
  const script=fs.readFileSync(path.join(__dirname,'../serve/web/portable-setup.js'),'utf8').replace(/loadAsrSettings\(\);\s*poll\(\);\s*scan\(\);\s*$/, '');
  vm.runInContext(script,context); vm.runInContext('render('+JSON.stringify(current)+')',context);
  return {nodes,calls,navigations,context,run:code=>vm.runInContext(code,context)};
}
test('T8 Smart is explicit, preserves 128K and switches pictures to Full',async()=>{
  const ui=setupPage(), prior=ui.context.fetch;
  const model={path:'D:/DS',label:'1214',family:'deepseek41',local_weights:true,vision_available:true,
    dspark_available:true,smart_available:true,turbo_available:true,context_limit:131072};
  ui.context.fetch=async(url,options)=>url==='/api/check'?{ok:true,json:async()=>({model})}:prior(url,options);
  ui.nodes['model-path'].value=model.path;
  const apply=m=>ui.run('applyModelCapabilities('+JSON.stringify(m)+')');
  apply(model);
  const speed=ui.nodes['deepseek-speed'];
  assert.equal(ui.nodes['smart-mode'].hidden,false);
  assert.notEqual(speed.value,'smart');
  speed.value='smart'; speed.onchange();
  assert.equal(ui.nodes.vision.value,'no');
  assert.match(ui.nodes['deepseek-hint'].textContent,/0\.1\.91/);
  ui.nodes['mode-frames'].onclick();
  assert.equal(ui.nodes.vision.value,'gpu');
  assert.equal(speed.value,'full');
  speed.value='smart'; speed.onchange();
  ui.nodes.context.value='131072';
  await ui.run('importSelectedModel()');
  const saved=ui.calls.find(c=>c.url==='/api/import').body;
  assert.equal(saved.speed,'smart');
  assert.equal(saved.vision,'no');
  assert.equal(saved.context,131072);
  apply({...model,smart_available:false});
  assert.equal(ui.nodes['smart-mode'].hidden,true);
  assert.equal(speed.value,'full');
  apply({...model,dspark_available:false});
  assert.equal(ui.nodes['smart-mode'].disabled,true);
});

test('Smart chat badge separates proposal counters, memory bypass, startup fallback and unload',()=>{
  const el={dataset:{}};
  const ctx=vm.createContext({$:()=>el,t8Text:a=>a});
  vm.runInContext(source.slice(source.indexOf('function renderSmart('),source.indexOf('function render(m)')),ctx);
  const show=(fields={},state='idle')=>ctx.renderSmart({version:'0.1.91',route:'verified',draft_loaded:true,...fields},{state});
  show({offered:10,accepted:8});
  assert.match(el.textContent,/上轮采纳 8\/10/);
  show({offered:10,accepted:8,expert_cache_gb:'62',last_request:{finish:'stop',first_body_s:1.8,first_token_s:.25,elapsed_s:4.2}});
  assert.match(el.textContent,/上轮正文首字 1\.8 s · 上轮总计 4\.2 s/);
  assert.match(el.title,/首 token 0\.25 s/);
  assert.match(el.title,/62 GB/);
  show({draft_loaded:false,direct_for_memory:true,reason:'suffix',offered:16,accepted:16});
  assert.match(el.textContent,/未加载草稿.*上轮后缀采纳 16\/16/);
  assert.doesNotMatch(el.textContent,/草稿已加载/);
  show({prefill_chunk:1536});
  assert.match(el.title,/独立预填充分块 1536/);
  ctx.renderSmart({route:'waiting'},{state:'unloaded'},true);
  assert.match(el.textContent,/正在加载模型/);
  assert.doesNotMatch(el.textContent,/上轮|草稿已加载/);
  show({last_request:{finish:'cancel',elapsed_s:6}});
  assert.doesNotMatch(el.textContent,/总计/);
  show({route:'full',reason:'short'});
  assert.match(el.textContent,/短请求直出/);
  assert.doesNotMatch(el.textContent,/采纳/);
  show({route:'full',draft_loaded:false,direct_for_memory:true});
  assert.match(el.textContent,/显存紧张/);
  show({fallback:true,version:'0.1.59'});
  assert.equal(el.dataset.fallback,'true');
  assert.match(el.textContent,/回退 Full/);
  ctx.t8Text=(a,b)=>b;
  show({},'unloaded');
  assert.match(el.textContent,/Awaiting load/);
  assert.doesNotMatch(el.textContent,/Drafter loaded/);
  ctx.renderSmart(undefined,{});
  assert.equal(el.hidden,true);
});

test('1214 file selection resolves its pack and waits for the choice of GPU pictures before importing',async()=>{
  const ui=setupPage(), prior=ui.context.fetch, root='F:/移动模型';
  const model={path:root,label:'DeepSeek 1214',family:'deepseek41',local_weights:true,vision_available:true,dspark_available:false};
  ui.context.fetch=async(url,options)=>{
    if(url==='/api/browse-deepseek')return {ok:true,json:async()=>({path:root+'/weights/OpenUncensored-1214.gguf'})};
    if(url==='/api/check')return {ok:true,json:async()=>({model})};
    return prior(url,options);
  };
  await ui.nodes['browse-deepseek'].onclick();
  assert.equal(ui.nodes['model-path'].value,root);
  assert.equal(ui.calls.filter(c=>c.url==='/api/import').length,0);
  assert.equal(ui.nodes['dspark-mode'].disabled,true);
  assert.equal(ui.nodes['mode-native'].hidden,true);
  assert.equal(ui.nodes['mode-frames'].disabled,false);
  ui.nodes['mode-frames'].onclick();
  assert.equal(ui.nodes.vision.value,'gpu');
  await ui.run('importSelectedModel()');
  const saved=ui.calls.find(c=>c.url==='/api/import').body;
  assert.equal(saved.path,root);assert.equal(saved.vision,'gpu');assert.equal(saved.native_video,false);
  ui.run("applyModelCapabilities({family:'deepseek41',vision_available:false})");
  assert.equal(ui.nodes.vision.value,'no');assert.equal(ui.nodes['mode-frames'].disabled,true);
});
test('setup form follows the actual switched API port and the next model uses it', async () => {
  const ui=setupPage();
  ui.run("render({...state, defaults:{...state.defaults,port:8081},chat_url:'http://127.0.0.1:8081/'})");
  assert.equal(Number(ui.nodes.port.value),8081);
  await ui.run('importSelectedModel()');
  const call=ui.calls.find(c=>c.url==='/api/import');
  assert.equal(call.body.port,8081);
});
test('OrcaRouter Qwen4 import clears video and omits unsupported drafting even if previously checked', async () => {
  const ui=setupPage();
  ui.run("$('q4-mtp').checked=true;$('q4-loop').checked=true");
  const orig=ui.context.fetch;
  ui.context.fetch=async (url,options)=>{
    if(url==='/api/check')return {ok:true,json:async()=>({model:{path:JSON.parse(options.body).path,family:'qwen4-35b-a3b',shape_engine:true,text_only:true,vision_available:false,qwen4_sidecars:false}})};
    return orig(url,options);
  };
  await ui.run('importSelectedModel()');
  const body=ui.calls.find(c=>c.url==='/api/import').body;
  assert.equal(ui.nodes['q4-sidecars'].hidden,true);
  assert.equal(body.vision,'no');
  assert.equal(body.native_video,false);
  assert.ok(!('qwen4_mtp' in body) && !('qwen4_loop' in body));
  ui.run("applyModelCapabilities({family:'qwen4-35b-a3b',shape_engine:true,vision_available:true,qwen4_sidecars:true})");
  assert.equal(ui.nodes['q4-sidecars'].hidden,false);
});

test('switching Qwen4 folders restores saved context in the form and the import request', async()=>{
  for (const context of [8192,65536]) {
    const ui=setupPage(), fetch=ui.context.fetch;
    const model={family:'qwen4-35b-a3b',shape_engine:true,path:'B',api_model_id:'same',vision_available:true,
      qwen4_temporal:true,qwen4_saved_mode:'native',qwen4_saved_context:context,qwen4_sidecars:false};
    ui.context.fetch=async(url,opt)=>url==='/api/check'?{ok:true,json:async()=>({model})}:fetch(url,opt);
    ui.nodes['model-path'].value='B';
    await ui.run('check()');
    assert.equal(Number(ui.nodes.context.value),context);
    await ui.run('importSelectedModel()');
    assert.equal(ui.calls.find(c=>c.url==='/api/import').body.context,context);
  }
});

test('Qwen4 context follows folder changes but respects a manual edit or explicit CLI choice', ()=>{
  const ui=setupPage();
  const choose=(path,size)=>ui.run("applyModelCapabilities("+JSON.stringify({path,api_model_id:'same',family:'qwen4-35b-a3b',shape_engine:true,qwen4_saved_context:size})+")");
  choose('A',65536);choose('B',8192);
  assert.equal(ui.nodes.context.value,'8192');
  choose('C',undefined);
  assert.equal(ui.nodes.context.value,'32768');
  ui.run("state.context_explicit=true");
  choose('D',8192);
  assert.equal(ui.nodes.context.value,'32768');
  ui.run("state.context_explicit=false");
  ui.nodes.context.value='16384';ui.nodes.context.oninput();
  choose('D',8192);choose('E',65536);
  assert.equal(ui.nodes.context.value,'16384');
});

test('late update check status and errors cannot undo an accepted update or restore',async()=>{
  for (const fail of [false,true]) {
    const ui=setupPage();
    ui.run("render({...state,update:{state:'ready',supported:true,available:true,message:'Available'}})");
    const snapshot=ui.run('state');
    let release,notify;
    const started=new Promise(resolve=>notify=resolve);
    ui.context.fetch=async url=>url==='/api/status'?new Promise(resolve=>{release=resolve;notify();}):{ok:true,json:async()=>({accepted:true})};
    const check=ui.nodes['update-check'].onclick();
    await started;
    await ui.run(fail?"requestUpdate('/api/update/restore',{},'restoring')":"requestUpdate('/api/update/start',{},'working')");
    release({ok:!fail,json:async()=>fail?{error:'late failure'}:snapshot});
    await check;
    assert.equal(ui.run('state.job.state'),'updating');
    assert.equal(ui.nodes.save.disabled,true);
    assert.equal(ui.nodes['error-box'].hidden,true);
  }
});

test('setup polling preserves an unsaved user port edit', () => {
  const ui=setupPage();ui.nodes.port.value='9123';
  ui.run("render({...state, defaults:{...state.defaults,port:8081},chat_url:'http://127.0.0.1:8081/'})");
  assert.equal(ui.nodes.port.value,'9123');
});
test('manually entered DeepSeek pack applies text-only limits before import and restores Qwen choices',async()=>{
  const ui=setupPage(false,false,'deepseek41');
  ui.nodes['model-path'].value='D:/existing native pack';
  ui.nodes['deepseek-speed'].value='full';
  await ui.run('importSelectedModel()');
  const sent=ui.calls.find(c=>c.url==='/api/import').body;
  assert.equal(sent.path,'D:/existing native pack');assert.equal(sent.context,8192);
  assert.equal(sent.vision,'no');assert.equal(sent.native_video,false);assert.equal(sent.speed,'full');
  assert.equal(ui.nodes['deepseek-options'].hidden,false);
  ui.run("applyModelCapabilities({family:'qwen'})");
  assert.equal(ui.nodes.context.value,'32768');assert.equal(ui.nodes.vision.value,'gpu');
  assert.equal(ui.nodes['native-video'].checked,true);assert.equal(ui.nodes['deepseek-options'].hidden,true);
});

test('DeepSeek DSpark shortcut previews six experts without changing the running model',async()=>{
  const ui=setupPage();
  const prior=ui.context.fetch;
  const model={path:'D:/DS',label:'DeepSeek',family:'deepseek41',dspark_available:true,turbo_available:true,vision_available:true};
  ui.context.fetch=async(url,opt)=>url==='/api/models'?{ok:true,json:async()=>({models:[model]})}:prior(url,opt);
  await ui.run('scan()');
  const quick=ui.nodes.candidates.children[0].querySelector('.candidate-turbo');
  quick.onclick();
  assert.equal(ui.nodes['model-path'].value,'D:/DS');
  assert.equal(ui.nodes['deepseek-speed'].value,'dspark');
  assert.ok(ui.nodes['deepseek-speed'].focused);
  assert.match(ui.nodes['deepseek-hint'].textContent,/6 个专家/);
  assert.equal(ui.calls.filter(c=>['/api/stop','/api/import'].includes(c.url)).length,0);
  ui.run("render({...state,job:{state:'starting'}})");
  assert.equal(quick.disabled,true);
});

test('Quality preselects six experts without stopping, persists via import and never falls back to Turbo',async()=>{
  const ui=setupPage(false,false,'deepseek41');
  const model={path:'D:/DS',family:'deepseek41',dspark_available:true,turbo_available:true,sprint_available:true,
               quality_available:true,vision_available:true};
  ui.context.t8model=model;
  const prior=ui.context.fetch;
  ui.context.fetch=async(url,opt)=>url==='/api/models'?{ok:true,json:async()=>({models:[model]})}:
    url==='/api/check'?{ok:true,json:async()=>({model})}:prior(url,opt);
  await ui.run('scan()');
  const quick=ui.nodes.candidates.children[0].querySelector('.candidate-turbo');
  assert.match(quick.textContent,/质量优先/);
  quick.onclick();
  const speed=ui.nodes['deepseek-speed'];
  assert.equal(speed.value,'quality');
  assert.equal(ui.nodes['quality-mode'].disabled,false);
  assert.equal(ui.nodes.vision.value,'no');
  assert.match(ui.nodes['deepseek-hint'].textContent,/6 个专家/);
  assert.equal(ui.calls.filter(c=>['/api/stop','/api/import'].includes(c.url)).length,0);
  ui.nodes.vision.value='gpu';ui.nodes.vision.onchange();
  assert.equal(speed.value,'full');
  speed.value='quality';speed.onchange();
  await ui.run('importSelectedModel()');
  const body=ui.calls.find(c=>c.url==='/api/import').body;
  assert.equal(body.speed,'quality');
  assert.equal(body.vision,'no');
  ui.run('applyModelCapabilities({...t8model,quality_available:false})');
  assert.equal(speed.value,'full');
  assert.equal(ui.nodes['quality-mode'].hidden,true);
});

test('DeepSeek menu has no retired presets or links to them',()=>{
  const html=fs.readFileSync(path.join(__dirname,'../serve/web/portable-setup.html'),'utf8');
  const menu=html.split('<select id="deepseek-speed"')[1].split('</select>')[0];
  assert.deepEqual([...menu.matchAll(/value="([^"]+)"/g)].map(m=>m[1]).sort(),
    ['balance4','dspark','faster','full','light3','quality','smart']);
  assert.doesNotMatch(menu,/Sprint|Turbo|2 个专家|2 专家|冲刺/);
});

for (const [mode,count] of [['balance4',4],['light3',3]]) {
  test(mode+' uses the stock verifier and never silently enables vision',async()=>{
    const ui=setupPage(false,false,'deepseek41');
    const model={family:'deepseek41',path:'D:/DS',dspark_available:true,turbo_available:true,vision_available:true};
    ui.context.t8model=model;
    ui.context.savedMode=mode;
    ui.run("initialized=false; selectedFamily=null; render({...state,model:t8model,defaults:{...state.defaults,path:'D:/DS',speed:savedMode,vision:'no'}})");
    const speed=ui.nodes['deepseek-speed'];
    assert.equal(speed.value,mode);
    assert.equal(ui.nodes[mode+'-mode'].disabled,false);
    assert.ok(ui.nodes['deepseek-hint'].textContent.includes(count+' 个专家'));
    ui.nodes.vision.value='gpu';ui.nodes.vision.onchange();
    assert.equal(speed.value,mode==='light3'?'light3':'full');
    ui.nodes.vision.value='no';ui.nodes.vision.onchange();
    speed.value=mode;speed.onchange();
    assert.equal(ui.nodes.vision.value,'no');
    assert.equal(ui.calls.filter(c=>['/api/stop','/api/import'].includes(c.url)).length,0);
    const prior=ui.context.fetch;
    ui.context.fetch=async(url,opt)=>url==='/api/check'?{ok:true,json:async()=>({model})}:prior(url,opt);
    await ui.run('importSelectedModel()');
    const body=ui.calls.find(c=>c.url==='/api/import').body;
    assert.equal(body.speed,mode);
    assert.equal(body.vision,'no');
    ui.run('applyModelCapabilities({...t8model,dspark_available:false})');
    assert.equal(speed.value,'full');
    assert.equal(ui.nodes[mode+'-mode'].hidden,true);
  });
}

test('Light3 keeps three experts when toggling GPU vision and saves the selected media mode',async()=>{
  const ui=setupPage(false,false,'deepseek41');
  const model={family:'deepseek41',path:'D:/DS',dspark_available:true,turbo_available:true,vision_available:true};
  ui.context.t8model=model;
  ui.run("initialized=false; selectedFamily=null; render({...state,model:t8model,defaults:{...state.defaults,path:'D:/DS',speed:'light3',vision:'gpu'}})");
  assert.equal(ui.nodes['light3-mode'].disabled,false);
  for(const view of ['gpu','no','gpu']){
    ui.nodes.vision.value=view;ui.nodes.vision.onchange();
    assert.equal(ui.nodes['deepseek-speed'].value,'light3');
    assert.match(ui.nodes['deepseek-hint'].textContent,/3 个专家/);
  }
  const prior=ui.context.fetch;
  ui.context.fetch=async(url,opt)=>url==='/api/check'?{ok:true,json:async()=>({model})}:prior(url,opt);
  await ui.run('importSelectedModel()');
  const body=ui.calls.find(c=>c.url==='/api/import').body;
  assert.equal(body.speed,'light3');
  assert.equal(body.vision,'gpu');
  ui.run('applyModelCapabilities({...t8model,turbo_available:false})');
  assert.equal(ui.nodes['deepseek-speed'].value,'full');
  assert.equal(ui.nodes['light3-mode'].hidden,true);
  assert.equal(ui.nodes['dspark-mode'].disabled,false);
  ui.run('applyModelCapabilities({...t8model,dspark_available:false})');
  assert.equal(ui.nodes['light3-mode'].disabled,true);
  assert.equal(ui.nodes['dspark-mode'].disabled,true);
});

test('DeepSeek Faster is explicit and first entering Qwen restores visual defaults',async()=>{
  const ui=setupPage(false,false,'deepseek41');ui.nodes['deepseek-speed'].value='faster';
  await ui.run('importSelectedModel()');
  assert.equal(ui.calls.find(c=>c.url==='/api/import').body.speed,'faster');
  ui.run("qwenSettings=null;applyModelCapabilities({family:'qwen'})");
  assert.equal(ui.nodes.vision.value,'auto');assert.equal(ui.nodes.context.value,'32768');
});

test('LAN base URLs require ready authenticated service and private IPv4 matching the actual API port',async()=>{
  const ui=setupPage();
  ui.run("render({...state,api_connection:{model_id:'live-id',base_url:'http://127.0.0.1:8080/v1',api_key_required:true,lan_base_urls:['http://8.8.8.8:8080/v1','http://192.168.0.5:9999/v1','http://192.168.0.5:8080/v1?key=secret','http://192.168.0.5:8080/v1']}})");
  assert.equal(ui.nodes['lan-connection'].hidden,false);assert.equal(ui.nodes['lan-base-url'].value,'http://192.168.0.5:8080/v1');
  ui.context.navigator={clipboard:{writeText:async value=>assert.equal(value,'http://192.168.0.5:8080/v1')}};
  await ui.nodes['copy-lan-base'].onclick();
  ui.run("render({...state,job:{state:'starting'}})");assert.equal(ui.nodes['lan-connection'].hidden,true);
  assert.equal(ui.nodes['lan-base-url'].value,'');
});
test('LAN settings generate a key, reject clearing in LAN mode, and submit without navigation',async()=>{
  const ui=setupPage();assert.equal(ui.nodes['api-scope'].value,'local');
  ui.nodes['generate-network-key'].onclick();assert.match(ui.nodes['network-key'].value,/^strata_[0-9a-f]{48}$/);
  ui.nodes['api-scope'].value='lan';ui.nodes['clear-network-key'].checked=true;ui.nodes['api-scope'].onchange();
  assert.equal(ui.nodes['clear-network-key'].checked,false);assert.equal(ui.nodes['clear-network-key'].disabled,true);
  await ui.nodes['network-form'].onsubmit({preventDefault(){}});
  const call=ui.calls.find(c=>c.url==='/api/network');assert.equal(call.body.scope,'lan');assert.equal(call.body.clear_api_key,false);
  assert.match(call.body.api_key,/^strata_/);assert.equal(ui.nodes['network-key'].value,'');
  assert.equal(ui.nodes['save-network'].disabled,true);assert.equal(ui.navigations.length,0);
});
test('model card immediately switches on both new and already-running older launchers',async()=>{
  for (const legacy of [false,true]) {
    const ui=setupPage(legacy); await ui.run('scan()');
    await ui.nodes.candidates.children[0].querySelector('.candidate-select').onclick(); assert.equal(ui.calls.filter(c=>c.url==='/api/import').length,0);
    await ui.nodes.candidates.children[1].querySelector('.candidate-select').onclick();
    const lifecycle=ui.calls.filter(c=>['/api/import','/api/stop'].includes(c.url)).map(c=>c.url);
    assert.deepEqual(lifecycle,legacy?['/api/import','/api/stop','/api/import']:['/api/import']);
    assert.equal(ui.calls.filter(c=>c.url==='/api/import').at(-1).body.path,'E:\\new');
    assert.equal(ui.navigations.length,0,'Do not enter the old model chat during a switch');
    ui.run("render({...state,job:{state:'ready',message:'ready'}})");
    assert.deepEqual(ui.navigations,['http://127.0.0.1:8080/']);
  }
});
test('invalid model selection does not stop the running backend',async()=>{
  const ui=setupPage(false,true); await ui.run('scan()'); await ui.nodes.candidates.children[1].querySelector('.candidate-select').onclick();
  assert.equal(ui.calls.filter(c=>c.url==='/api/stop').length,0); assert.equal(ui.nodes['error-box'].hidden,false);
});

test('updater acknowledgement shows progress instead of the stale new-version message',async()=>{
  const ui=setupPage();
  ui.run("render({...state,update:{supported:true,state:'ready',available:true,message:'发现新版本'}})");
  await ui.nodes['update-start'].onclick();
  assert.equal(ui.run('state.job.state'),'updating');
  assert.match(ui.nodes['update-message'].textContent,/确认更新程序/);
  assert.equal(ui.nodes.save.disabled,true);
});

test('the old update page reloads its token after the same installation restarts',async()=>{
  const ui=setupPage();let reloads=0;
  ui.context.window.location.replace=url=>{assert.equal(url,'/');reloads++;};
  ui.run("render({...state,app_root:'E:/Strata',instance_id:'old',version:'1',job:{state:'updating',message:'working'}})");
  ui.context.fetch=async()=>({ok:true,json:async()=>({service:'strata-portable-ui',app_root:'E:/Strata',instance_id:'new',version:'1'})});
  await ui.run('reconnectAfterUpdate()');assert.equal(reloads,1);
});

test('an unrelated service or the original launcher cannot trigger an update-page reload',async()=>{
  const ui=setupPage();let reloads=0;
  ui.context.window.location.replace=()=>{reloads++;};
  ui.run("render({...state,app_root:'E:/Strata',instance_id:'old',version:'1',job:{state:'updating',message:'working'}})");
  for(const identity of [
    {service:'strata-portable-ui',app_root:'E:/Other',instance_id:'new',version:'2'},
    {service:'strata-portable-ui',app_root:'E:/Strata',instance_id:'old',version:'1'},
    {service:'llama.cpp',app_root:'E:/Strata',instance_id:'new',version:'2'},
  ]) {
    ui.context.fetch=async()=>({ok:true,json:async()=>identity});
    await ui.run('reconnectAfterUpdate()');
  }
  assert.equal(reloads,0);
});

test('a slow update exposes recovery instructions without declaring a failure',async()=>{
  const ui=setupPage();
  ui.run("clearError();render({...state,job:{state:'updating',message:'working'}});updateStartedAt=Date.now()-121000");
  ui.context.fetch=async()=>{throw Error('network unavailable');};
  await ui.run('reconnectAfterUpdate()');
  assert.notEqual(ui.nodes['error-box'].hidden,false);
  assert.match(ui.nodes['update-message'].textContent,/UPDATE-PORTABLE\.bat/);
  assert.match(ui.nodes['update-message'].textContent,/update-helper\.log/);
});

test('a lost update reply keeps the old page in reconnect mode',async()=>{
  const ui=setupPage();
  ui.run("render({...state,update:{supported:true,state:'ready',available:true,message:'new'}})");
  ui.context.fetch=async()=>{throw Error('launcher exited before acknowledgement');};
  await ui.nodes['update-start'].onclick();
  assert.equal(ui.run('state.job.state'),'updating');
  assert.equal(ui.nodes.save.disabled,true);
  assert.match(ui.nodes['update-message'].textContent,/update-helper\.log/);
});

test('an explicit rejected update restores the usable settings page',async()=>{
  const ui=setupPage();
  ui.run("render({...state,job:{state:'idle',message:'idle'},update:{supported:true,state:'ready',available:true,message:'new'}})");
  ui.context.fetch=async()=>({ok:false,json:async()=>({error:'update not available'})});
  await ui.nodes['update-start'].onclick();
  assert.equal(ui.run('state.job.state'),'idle');
  assert.equal(ui.nodes['error-box'].hidden,false);
  assert.match(ui.nodes['error-detail'].textContent,/not available/);
});

test('a lost reply followed by a confirmed running update does not show a false error',async()=>{
  const ui=setupPage();ui.run('clearError()');
  ui.context.fetch=async url=>{
    if(url==='/api/update/start')throw Error('reply lost');
    return {ok:true,json:async()=>ui.run("({...state,job:{state:'updating',message:'confirmed working'}})")};
  };
  await ui.nodes['update-start'].onclick();
  assert.equal(ui.run('state.job.state'),'updating');
  assert.equal(ui.nodes['error-box'].hidden,true);
  assert.match(ui.nodes['update-message'].textContent,/confirmed working/);
});

test('restore controls recover after rejection and remain frozen only while updating',async()=>{
  const ui=setupPage();
  ui.context.fetch=async url=>url==='/api/update/backups'?{ok:true,json:async()=>({backups:[
    {id:'a'.repeat(32),available:true,to_version:'new',from_version:'old'},
    {id:'b'.repeat(32),available:false,to_version:'other',from_version:'older'}]})}:
    {ok:false,json:async()=>({error:'fixture backup refused'})};
  await ui.nodes['backup-list'].onclick();
  const buttons=ui.nodes['backup-versions'].querySelectorAll('.backup-restore');
  assert.equal(buttons[0].disabled,false);assert.equal(buttons[1].disabled,true);
  await buttons[0].onclick();
  assert.equal(buttons[0].disabled,false);assert.equal(buttons[1].disabled,true);
  ui.run("render({...state,job:{state:'updating',message:'working'}})");
  assert.equal(buttons[0].disabled,true);assert.equal(ui.nodes['backup-list'].disabled,true);
  ui.run("render({...state,job:{state:'error',message:'failed'}})");
  assert.equal(buttons[0].disabled,false);assert.equal(buttons[1].disabled,true);
  assert.equal(ui.nodes['backup-list'].disabled,false);
});

test('a stalled status request is aborted and releases the polling lock',async()=>{
  const ui=setupPage();const timers=[];
  ui.context.setTimeout=fn=>{timers.push(fn);return timers.length;};
  ui.context.clearTimeout=()=>{};
  ui.context.fetch=async(_url,options)=>new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>reject(Error('timed out'))));
  const polling=ui.run('poll()');assert.equal(ui.run('polling'),true);
  timers[0]();await polling;
  assert.equal(ui.run('polling'),false);
  assert.match(ui.nodes['error-detail'].textContent,/timed out/);
});
test('DSH connection uses the live API ID, copies it, and clears during a switch',async()=>{
  const ui=setupPage(), copied=[];
  ui.context.navigator={clipboard:{writeText:async value=>copied.push(value)}};
  ui.run("render({...state,api_connection:{model_id:'live-sc117-id',base_url:'http://127.0.0.1:8080/v1',api_key_required:false}})");
  assert.equal(ui.nodes['api-connection'].hidden,false);
  assert.equal(ui.nodes['api-model-id'].value,'live-sc117-id');
  assert.equal(ui.nodes['api-base-url'].value,'http://127.0.0.1:8080/v1');
  assert.equal(ui.nodes['api-models-link'].href,'http://127.0.0.1:8080/v1/models');
  await ui.nodes['copy-api-model'].onclick(); await ui.nodes['copy-api-base'].onclick();
  assert.deepEqual(copied,['live-sc117-id','http://127.0.0.1:8080/v1']);
  ui.run("render({...state,job:{state:'starting',message:'switching'}})");
  assert.equal(ui.nodes['api-connection'].hidden,true); assert.equal(ui.nodes['api-model-id'].value,'');
  assert.equal(ui.nodes['api-base-url'].value,''); assert.equal(ui.nodes['api-copy-status'].textContent,'');
  assert.equal(ui.nodes['api-models-link'].href,undefined);
  await ui.nodes['copy-api-model'].onclick(); assert.equal(copied.length,2);
});
test('DSH copy falls back to selecting text and rejects a mismatched API origin',async()=>{
  const ui=setupPage();
  ui.run("render({...state,api_connection:{model_id:'actual-id',base_url:'http://127.0.0.1:8080/v1',api_key_required:true}})");
  await ui.nodes['copy-api-model'].onclick();
  assert.equal(ui.nodes['api-model-id'].selected,true);
  assert.ok(ui.nodes['api-copy-status'].textContent.includes('Ctrl+C'));
  assert.ok(ui.nodes['api-key-hint'].textContent.includes('你为此服务设置的密钥'));
  ui.run("render({...state,api_connection:{model_id:'actual-id',base_url:'https://other.invalid/v1'}})");
  assert.equal(ui.nodes['api-connection'].hidden,true); assert.equal(ui.nodes['api-model-id'].value,'');
});
test('model card copy uses the current API ID and never switches or stops a model',async()=>{
  const ui=setupPage(), copied=[];
  ui.context.navigator={clipboard:{writeText:async value=>copied.push(value)}};
  ui.run("render({...state,api_connection:{model_id:'actual-old-id',base_url:'http://127.0.0.1:8080/v1'}})");
  await ui.run('scan()');
  const [current, other]=ui.nodes.candidates.children;
  assert.equal(current.querySelector('.candidate-api-label').textContent,'当前 API 模型 ID');
  assert.equal(current.querySelector('.candidate-api-id').value,'actual-old-id');
  assert.equal(other.querySelector('.candidate-api-id').value,'configured-new-id');
  assert.equal(other.querySelector('.candidate-api-id').readOnly,true);
  other.querySelector('.candidate-api-id').onclick();
  assert.equal(other.querySelector('.candidate-api-id').selected,true);
  await current.querySelector('.candidate-copy').onclick(); await other.querySelector('.candidate-copy').onclick();
  assert.deepEqual(copied,['actual-old-id','configured-new-id']);
  assert.equal(ui.calls.filter(c=>['/api/import','/api/stop'].includes(c.url)).length,0);
  assert.equal(ui.nodes['model-path'].value,'E:\\old'); assert.equal(ui.navigations.length,0);
});
test('model card copy remains available during a switch and falls back when clipboard is denied',async()=>{
  const ui=setupPage(); await ui.run('scan()');
  const card=ui.nodes.candidates.children[1], field=card.querySelector('.candidate-api-id');
  ui.context.navigator={clipboard:{writeText:async()=>{throw new Error('denied');}}};
  let legacyCopies=0; ui.context.document.execCommand=command=>{assert.equal(command,'copy');legacyCopies++;return true;};
  ui.run("render({...state,job:{state:'starting',message:'switching'}})");
  assert.equal(card.querySelector('.candidate-select').disabled,true);
  assert.equal(card.querySelector('.candidate-copy').disabled,false);
  await card.querySelector('.candidate-copy').onclick();
  assert.equal(legacyCopies,1); assert.equal(field.selected,true);
  assert.equal(card.querySelector('.candidate-copy-status').textContent,'已复制。');
  assert.equal(ui.calls.filter(c=>['/api/import','/api/stop'].includes(c.url)).length,0);
});
test('speech evidence preserves utterance identity and never assigns words to microframes',()=>{
  const value={contract_version:1,timeline:'input',status:'complete',cues:[{id:'u1',start_s:1,end_s:8,text:'一句完整对白'}]};
  const a=S.overlap(value,1,1.333)[0],b=S.overlap(value,1.333,1.666)[0];
  assert.equal(a.id,b.id);assert.equal(b.start_s,1);assert.equal(b.end_s,8);assert.equal(b.text,'一句完整对白');
  assert.deepEqual(S.overlap(value,8,9),[]);assert.equal(S.groups(value).length,1);
});
test('automatic ASR happens once for the selected window and imported subtitles bypass model loading',async()=>{
  for(const imported of [false,true]) {
    const ui=videoPage(); ui.fields['video-processing'].value='segmented';ui.fields['video-duration'].value=10;
    await ui.run('addVideo({name:"clip.mp4",size:1000})');
    if(imported)ui.fields['video-timed-transcript'].value='1\n00:00:01,000 --> 00:00:02,000\n向右移动';
    const result=await ui.run('prepareVideoSpeech(attachments[0],new AbortController().signal,()=>{})');
    assert.equal(result.cues[0].id,'u1');
    assert.equal(ui.calls.filter(c=>c.url==='v1/video/transcribe').length,imported?0:1);
    assert.equal(ui.calls.filter(c=>c.url==='v1/asr/capabilities').length,imported?0:1);
    if(!imported){const request=ui.calls.find(c=>c.url==='v1/video/transcribe').body;assert.equal(request.start_s,0);assert.equal(request.end_s,10);}
  }
});
test('dense visual stages get only overlapping dialogue and final fusion uses unique cues',async()=>{
  const ui=videoPage();ui.fields['video-processing'].value='segmented';ui.fields['video-duration'].value=2;
  ui.fields['video-fps'].value=24;
  await ui.run('addVideo({name:"clip.mp4",size:1000})');
  ui.run("attachments[0].speech={contract_version:1,timeline:'input',status:'complete',cues:[{id:'u1',start_s:0,end_s:1,text:'向右移动'}]}");
  const output=await ui.run("analyzeVideoSegments(attachments[0],'分析',{},new AbortController().signal,()=>{})");
  const calls=ui.calls.filter(c=>c.url==='v1/chat/completions');
  const observations=calls.filter(c=>Array.isArray(c.body.messages[0].content));
  assert.equal(observations.length,6);
  assert.ok(observations[0].body.messages[0].content[0].text.includes('[u1'));
  assert.ok(!observations.at(-1).body.messages[0].content[0].text.includes('[u1'));
  const fusion=calls.filter(c=>typeof c.body.messages[0].content==='string' && c.body.messages[0].content.includes('\n对白：\n'));
  assert.equal(fusion.length,1);
  assert.deepEqual(fusion[0].body.messages[0].content.split('\n对白：\n')[1].split('\n').map(row=>JSON.parse(row).id),['u1']);
  assert.equal(output.speech.cues.length,1);
});

test('speech defaults off, ordinary dense analysis makes no ASR requests, and preview can be corrected',async()=>{
  const ui=videoPage();assert.equal(ui.fields['video-asr-enabled'].checked,false);
  ui.fields['video-processing'].value='segmented';ui.fields['video-duration'].value=2;ui.fields['video-fps'].value=24;
  await ui.run('addVideo({name:"clip.mp4",size:1000})');
  await ui.run("analyzeVideoSegments(attachments[0],'分析',{},new AbortController().signal,()=>{})");
  assert.equal(ui.calls.filter(call=>call.url.includes('/asr/')||call.url.endsWith('/transcribe')).length,0);
  ui.fields['video-timed-transcript'].value='1\n00:00:01,000 --> 00:00:02,000\n原对白';
  await ui.run('prepareVideoSpeech(attachments[0],new AbortController().signal,()=>{})');
  assert.equal(ui.fields['video-speech-preview'].hidden,false);
  ui.fields['video-speech-srt'].value='1\n00:00:01,000 --> 00:00:02,000\n校对白';
  ui.fields['video-speech-use'].onclick();
  assert.ok(ui.fields['video-timed-transcript'].value.includes('校对白'));
  await ui.run('addVideo({name:"another.mp4",size:1000},attachments[0])');
  assert.equal(ui.fields['video-speech-preview'].hidden,true);
  assert.equal(ui.fields['video-speech-srt'].value,'');
  assert.ok(ui.fields['video-timed-transcript'].value.includes('校对白'));
});

test('selected-window speech uses source clock in SRT and final dialogue groups',()=>{
  const value={contract_version:1,timeline:'selected_window',status:'complete',cues:[{id:'u1',start_s:.5,end_s:2,text:'校对对白'}]};
  assert.ok(S.srt(value,10).includes('00:00:10,500 --> 00:00:12,000'));
  assert.equal(JSON.parse(S.groups(value,5000,10)[0]).start_s,10.5);
  assert.throws(()=>S.validate({...value,status:'silence'}));
});

test('final dialogue fusion excludes subtitles outside the selected video window',()=>{
  const value={contract_version:1,timeline:'input',status:'complete',cues:[
    {id:'outside-before',start_s:0,end_s:5,text:'前面的对白'},
    {id:'overlap',start_s:9,end_s:11,text:'跨边界的完整对白'},
    {id:'inside',start_s:11,end_s:13,text:'片段对白'},
    {id:'outside-after',start_s:15,end_s:17,text:'后面的对白'}]};
  const groups=S.groups(value,5000,10,12).join('\n');
  assert.ok(!groups.includes('outside-before'));assert.ok(!groups.includes('outside-after'));
  const first=JSON.parse(groups.split('\n')[0]);
  assert.equal(first.id,'overlap');assert.equal(first.start_s,9);assert.equal(first.overlap_start_s,10);
  assert.equal(first.text,'跨边界的完整对白');
});

test('audit R01: uploading six seconds then selecting twelve uses the current window on Send',async()=>{
  const ui=videoPage();ui.fields['video-duration'].value=6;ui.fields['video-duration'].onchange();
  await ui.run('addVideo({name:"twelve.mp4",size:1000})');installChat(ui);
  ui.fields['video-duration'].value=12;ui.fields['video-duration'].onchange();
  await ui.run('send()');
  const c=ui.run('messages[0].videos[0].analysis.coverage');
  assert.equal(c.window_end_s,12);assert.equal(c.sample_count,12);assert.equal(c.analysis_completed,true);
});

test('audit R02: changing video mode after upload resamples using the selected mode',async()=>{
  const ui=videoPage();ui.fields['video-mode'].value='frames';
  await ui.run('addVideo({name:"twelve.mp4",size:1000})');installChat(ui);
  ui.fields['video-mode'].value='native';await ui.run('send()');
  assert.equal(ui.calls.filter(c=>c.url==='v1/video/sample').at(-1).body.mode,'native');
  assert.equal(ui.calls.find(c=>c.body?.stream).body.messages[0].content.at(-1).mode,'native');
});

test('audit R03: unchanged single upload sends without decoding twice',async()=>{
  const ui=videoPage();await ui.run('addVideo({name:"twelve.mp4",size:1000})');installChat(ui);
  await ui.run('send()');assert.equal(ui.calls.filter(c=>c.url==='v1/video/sample').length,1);
});

test('audit R04: failed automatic resampling cannot send the old six-second attachment',async()=>{
  const ui=videoPage();ui.fields['video-duration'].value=6;ui.fields['video-duration'].onchange();
  await ui.run('addVideo({name:"twelve.mp4",size:1000})');installChat(ui);
  ui.fields['video-duration'].value=12;ui.fields['video-duration'].onchange();
  ui.context.fetch=async()=>({ok:false,json:async()=>({error:{message:'decode failure'}})});
  await ui.run('send()');assert.equal(ui.run('messages.length'),0);assert.equal(ui.run('busy'),null);
  assert.ok(ui.notices.some(row=>row.join(' ').includes('decode failure')));
});

test('audit R05: Stop during automatic resampling cancels before any inference or chat history entry',async()=>{
  const ui=videoPage();await ui.run('addVideo({name:"twelve.mp4",size:1000})');installChat(ui);
  ui.fields['video-duration'].value=12;ui.fields['video-duration'].onchange();
  let entered;const pending=new Promise(resolve=>entered=resolve);
  ui.context.fetch=async(url,options)=>{entered();return new Promise((resolve,reject)=>{
    options.signal.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')),{once:true});
  });};
  const sending=ui.run('send()');await pending;
  assert.equal(ui.fields['video-mode'].disabled,true);ui.run('busy.controller.abort()');await sending;
  assert.equal(ui.run('messages.length'),0);assert.equal(ui.run('busy'),null);
  assert.equal(ui.fields['video-mode'].disabled,false);
});

test('audit R06: explicitly selecting six seconds stays six, and Entire Video clears the restriction',async()=>{
  const ui=videoPage();ui.fields['video-start'].value=2;ui.fields['video-duration'].value=6;
  ui.fields['video-duration'].onchange();await ui.run('addVideo({name:"twelve.mp4",size:1000})');
  assert.equal(ui.run('attachments[0].plan.end_s'),8);
  ui.fields['video-entire'].onclick();await ui.run('synchronizePendingVideo(new AbortController().signal)');
  assert.equal(ui.run('attachments[0].plan.start_s'),0);assert.equal(ui.run('attachments[0].plan.end_s'),12);
});

test('audit R07: result labels distinguish a twelve-second window from a six-second last sample',()=>{
  const ui=videoPage();ui.context.labelVideo={manifest:{source:{duration_s:12}},analysis:{coverage:{
    window_start_s:0,window_end_s:12,sample_count:2,completed_segments:1,total_segments:1,
    first_sample_s:0,last_sample_s:6,max_sample_gap_s:6,analysis_completed:true}}};
  const text=ui.run('videoCoverageText(labelVideo)');
  assert.match(text,/原视频 12.00 秒/);assert.match(text,/分析范围 0.00–12.00 秒/);assert.match(text,/实际采样帧 0.00–6.00 秒/);
});

test('audit R08: a trimmed single clip explicitly maps relative frame labels onto input speech time',async()=>{
  const ui=videoPage();ui.fields['video-start'].value=6;
  await ui.run('addVideo({name:"twelve.mp4",size:1000})');installChat(ui);await ui.run('send()');
  const prompt=ui.calls.find(c=>c.body?.stream).body.messages[0].content[0].text;
  assert.match(prompt,/分析范围 6.00–12.00 秒/);assert.match(prompt,/加 6.000 秒/);
});

function emptySegment(segment) {
  return {part:null,empty_segment:true,manifest:{source:{duration_s:12,time_origin_s:5},frames:[],
    sampling:{start_s:segment.start_s,end_s:segment.end_s},coverage:{sample_count:0}}};
}
test('audit R09: source frame gaps do not truncate later visual windows or invent intervening frames',async()=>{
  const p=V.plan({source:{duration_s:12}},{max_frames:8,sampling_fps:24}),seen=[];
  const read=s=>s.index%3===0?sample({...s,max_frames:1,sampling_fps:1}):emptySegment(s);
  const r=await V.run({plan:p,first:read(p.segments[0]),sample:async s=>read(s),
    observe:async(v,s)=>{seen.push(s.index);return 'one actual frame';},merge:async()=> 'bounded summary'});
  assert.equal(r.coverage.window_end_s,12);assert.equal(r.coverage.completed_windows,36);
  assert.equal(r.coverage.empty_segments,24);assert.equal(r.coverage.visual_segments,12);assert.equal(seen.at(-1),33);
  assert.equal(r.coverage.analysis_completed,true);assert.match(r.evidence,/没有源视频画面帧/);
});

test('audit R10: an empty response from the wrong window is rejected',async()=>{
  const p=V.plan({source:{duration_s:12}},{max_frames:8,sampling_fps:24});
  const wrong=emptySegment({...p.segments[0],end_s:6});
  await assert.rejects(V.run({plan:p,first:wrong,sample:async()=>wrong,observe:async()=> 'bad',merge:async()=> 'bad'}),/不一致/);
});

test('audit R11: a wholly empty selected visual window retains timed dialogue without visual inference',async()=>{
  const ui=videoPage();ui.fields['video-processing'].value='segmented';ui.fields['video-duration'].value=1;
  ui.context.fetch=async(url,options)=>url==='v1/video/sample'?
    {ok:true,json:async()=>emptySegment({start_s:0,end_s:1})}:
    {ok:true,json:async()=>({choices:[{message:{content:'对白：继续'}}]})};
  await ui.run('addVideo({name:"vfr.mp4",size:1000})');
  ui.run("attachments[0].speech={contract_version:1,timeline:'input',status:'complete',cues:[{id:'u1',start_s:.1,end_s:.9,text:'继续'}]}");
  const r=await ui.run("analyzeVideoSegments(attachments[0],'分析',{},new AbortController().signal,()=>{})");
  assert.equal(r.coverage.sample_count,0);assert.equal(r.coverage.empty_segments,1);
  assert.ok(r.evidence.includes('继续'));assert.ok(r.evidence.includes('不能推断画面'));
});

test('audit R12: speech and visual analysis both use the updated twelve-second window exactly once',async()=>{
  const ui=videoPage();ui.fields['video-duration'].value=6;ui.fields['video-duration'].onchange();
  await ui.run('addVideo({name:"twelve.mp4",size:1000})');installChat(ui);
  const original=ui.context.fetch;ui.context.fetch=(url,options)=>url==='v1/chat/completions'?original(url,options):
    (options.body && url==='v1/video/transcribe' ? (ui.calls.push({url,body:JSON.parse(options.body)}),Promise.resolve({ok:true,json:async()=>({contract_version:1,timeline:'input',status:'complete',cues:[]})})) :
      url==='v1/asr/capabilities'||url==='v1/asr/status'?Promise.resolve({ok:true,json:async()=>({supported:true,phase:'completed'})}):original(url,options));
  ui.fields['video-duration'].value=12;ui.fields['video-duration'].onchange();ui.fields['video-asr-enabled'].checked=true;
  await ui.run('send()');const asr=ui.calls.filter(c=>c.url==='v1/video/transcribe');
  assert.equal(asr.length,1);assert.equal(asr[0].body.end_s,12);
  assert.equal(ui.run('messages[0].videos[0].analysis.coverage.window_end_s'),12);
});

test('old saved video history without window fields still renders and does not invent a duration',()=>{
  const ui=videoPage();ui.context.oldVideo={analysis:{coverage:{sample_count:8,first_sample_s:0,last_sample_s:6}}};
  const text=ui.run('videoCoverageText(oldVideo)');assert.match(text,/分析范围 \?–\? 秒/);
  assert.match(text,/实际采样帧 0.00–6.00 秒/);assert.ok(!text.includes('NaN'));
});

test('source reuse uploads once across all segments and timed speech, retaining no encoded original in the attachment',async()=>{
  const ui=videoPage(),original=ui.context.fetch;let uploads=0;
  ui.context.StrataVideoTasks={token:()=> 'a'.repeat(64),call:async(path,value)=>{
    if(path==='v1/video/sources'){uploads++;assert.equal(value.data,'fixture');return {id:'source'};}
    throw new Error('unexpected task');
  }};
  ui.context.fetch=async(path,options)=>path==='v1/video/capabilities'?{ok:true,json:async()=>({source_handles:true})}:original(path,options);
  ui.run("$('video-source-reuse').checked=true");ui.fields['video-processing'].value='segmented';ui.fields['video-fps'].value=24;
  await ui.run("addVideo({name:'clip.mp4',size:100})");
  assert.equal(ui.run('attachments[0].encoded'),undefined);assert.equal(uploads,1);
  ui.context.video=ui.run('attachments[0]');
  await ui.run("prepareVideoSpeech(video,new AbortController().signal,()=>{})");
  await ui.run("analyzeVideoSegments(video,'question',{},new AbortController().signal,()=>{})");
  assert.equal(uploads,1);
  const sources=ui.calls.filter(c=>['v1/video/sample','v1/video/transcribe'].includes(c.url));
  assert.ok(sources.length>18);assert.ok(sources.every(c=>c.body.source_id==='source' && !('data' in c.body)));
});

test('saved observation progress skips completed model calls after browser restart',async()=>{
  const p=V.plan({source:{duration_s:12}},{sampling_fps:2,max_frames:8}),controller=new AbortController();let saved,observations=0;
  await assert.rejects(V.run({plan:p,first:sample(p.segments[0]),sample:async s=>sample(s),
    observe:async()=>{observations++;return 'observed';},merge:async()=> 'merged',signal:controller.signal,
    checkpoint:async state=>{saved=structuredClone(state);if(state.notes.length===1)controller.abort();}}),{name:'AbortError'});
  assert.equal(observations,1);assert.equal(saved.notes.length,1);
  const result=await V.run({plan:p,first:null,resume:JSON.parse(JSON.stringify(saved)),sample:async s=>sample(s),
    observe:async()=>{observations++;return 'observed';},merge:async()=> 'merged',signal:new AbortController().signal});
  assert.equal(observations,3);assert.equal(result.coverage.sample_count,24);assert.equal(result.coverage.window_end_s,12);
});

test('restoring twice then removing the task does not opt the next draft into retention',async()=>{
  for (const reuse of [false,true]) {
    const ui=videoPage();installChat(ui);
    ui.fields['video-source-reuse'].checked=reuse;
    ui.fields['video-fps'].value='12';ui.fields['video-duration'].value='9';
    for (const phase of ['observe','complete']) {
      await thirdAuditResumeUI(ui,thirdAuditTask(phase));
      assert.ok(ui.run('attachments[0].task'));
      assert.equal(ui.fields['video-save-progress'].checked,true);
      assert.equal(ui.fields['video-source-reuse'].checked,true);
    }
    ui.run('attachments=[];updateVideoSampling()');
    assert.equal(ui.fields['video-save-progress'].checked,false);
    assert.equal(ui.fields['video-source-reuse'].checked,reuse);
    assert.equal(ui.fields['video-fps'].value,'12');
    assert.equal(ui.fields['video-duration'].value,'9');
  }
});

test('switching off reuse resamples inline and releases only a superseded upload',async()=>{
  const ui=reusableVideoPage(), original=ui.context.fetch;
  ui.fields['video-processing'].value='segmented';
  await ui.run("addVideo({name:'clip.mp4',size:100})");
  const old=ui.run('attachments[0]');
  ui.fields['video-source-reuse'].checked=false;
  ui.context.fetch=async()=>({ok:false,json:async()=>({error:{message:'retry later'}})});
  await assert.rejects(ui.run('synchronizePendingVideo(new AbortController().signal)'),/retry later/);
  assert.equal(ui.run('attachments[0]'),old);
  assert.equal(ui.retained.length,1);
  ui.context.fetch=original;
  await ui.run('synchronizePendingVideo(new AbortController().signal)');
  assert.equal(ui.run('attachments[0].source_id'),undefined);
  assert.equal(ui.run('attachments[0].encoded'),'fixture');
  assert.equal(ui.calls.at(-1).body.data,'fixture');
  assert.equal(ui.retained.length,2);
  assert.equal(ui.retained[1].path,'v1/video/sources/delete');
  assert.equal(ui.retained[1].value.source_id,old.source_id);
});

test('disabling progress while keeping reuse replaces the persistent upload with a temporary one',async()=>{
  const ui=reusableVideoPage(),call=ui.context.StrataVideoTasks.call;
  let id=0;
  ui.context.StrataVideoTasks.call=async(...args)=>{
    const result=await call(...args);
    return result.id?{id:String(++id)}:result;
  };
  ui.fields['video-processing'].value='segmented';
  ui.fields['video-save-progress'].checked=true;
  await ui.run("addVideo({name:'clip.mp4',size:100})");
  ui.fields['video-save-progress'].checked=false;
  await ui.run('synchronizePendingVideo(new AbortController().signal)');
  assert.equal(ui.run('attachments[0].source_id'),'2');
  assert.deepEqual(ui.retained.map(c=>c.value.persistent ?? c.value.source_id),[true,false,'1']);
});

test('uneven long video summaries shrink within the budget and resume at the exact pair',async()=>{
  const plan=V.plan({source:{duration_s:14}},{sampling_fps:4,max_frames:4});
  const resume={notes:plan.segments.map(s=>({start_s:s.start_s,end_s:s.end_s,frames:1,text:s.index?'x'.repeat(3000):'small'})),
    times:plan.segments.map(s=>s.start_s)};
  const controller=new AbortController();
  let saved,count=0;
  const merge=async text=>{assert.ok(text.length<=6000);count++;return text.includes('small')?'small':'z'.repeat(3000);};
  await assert.rejects(V.run({plan,resume,merge,signal:controller.signal,checkpoint:async state=>{
    if(state.merge_state?.paired && state.merge_state.next.length===1) {
      saved=structuredClone(state);controller.abort();
    }
  }}),{name:'AbortError'});
  const result=await V.run({plan,resume:saved,merge});
  assert.equal(result.notes.length,14);
  assert.equal(count,26);
  assert.ok(result.evidence.startsWith('small'));
  assert.ok(result.evidence.length<=6000);
});

test('existing partial greedy rounds retain their old boundaries until the next pass',async()=>{
  const plan=V.plan({source:{duration_s:5}},{sampling_fps:4,max_frames:4});
  const resume={notes:plan.segments.map(s=>({start_s:s.start_s,end_s:s.end_s,frames:1,text:'original'})),
    times:plan.segments.map(s=>s.start_s),phase:'merge',
    merge_state:{round:1,records:['s',...'abcd'.split('').map(c=>c.repeat(3000))],next:['s+a']}};
  const seen=[];
  const result=await V.run({plan,resume,merge:async text=>{seen.push(text[0]);return text[0];}});
  assert.deepEqual(seen,['b','c','d']);
  assert.equal(result.evidence,'s+a\n\nb\n\nc\n\nd');
});

test('abort during the last merge checkpoint never reports completion',async()=>{
  const plan=V.plan({source:{duration_s:1}},{sampling_fps:4,max_frames:4});
  const controller=new AbortController();
  await assert.rejects(V.run({plan,first:sample(plan.segments[0],1),observe:async()=>'done',signal:controller.signal,
    checkpoint:async state=>{if(state.phase==='merge')controller.abort();}}),{name:'AbortError'});
});

test('hierarchical merge resumes completed groups and does not repeat them',async()=>{
  const p=V.plan({source:{duration_s:12}},{sampling_fps:4,max_frames:4});let saved,merged=0;
  const controller=new AbortController();
  await assert.rejects(V.run({plan:p,first:sample(p.segments[0]),sample:async s=>sample(s),observe:async()=> 'x'.repeat(900),
    merge:async()=>{merged++;return 'short summary';},signal:controller.signal,checkpoint:async state=>{
      saved=structuredClone(state);if(state.merge_state?.next.length===1)controller.abort();}}),{name:'AbortError'});
  assert.equal(saved.notes.length,12);assert.equal(merged,1);
  await V.run({plan:p,first:null,sample:async()=>{throw new Error('must not sample again');},observe:async()=>{throw new Error('must not observe again');},
    merge:async()=>{merged++;return 'short summary';},resume:saved,signal:new AbortController().signal});
  assert.equal(merged,2);
});

test('boundary continuity provides previous image and bounded historical text without counting it twice',async()=>{
  const p=V.plan({source:{duration_s:12}},{sampling_fps:2,max_frames:8});const bridges=[];
  const result=await V.run({plan:p,first:sample(p.segments[0]),sample:async s=>sample(s),continuity:true,
    observe:async sampled=>{bridges.push(sampled.bridge_frame);assert.ok(sampled.history.length<=4000);return 'chronological note';},
    merge:async()=> 'merged',signal:new AbortController().signal});
  assert.equal(bridges[0],null);assert.equal(bridges[1].source_timestamp_s,8.5);
  assert.equal(result.coverage.sample_count,24);
});

test('actual restore control freezes the saved plan when container duration differs slightly from entered seconds',async()=>{
  const ui=videoPage();ui.context.document={createElement:()=>element()};ui.context.busy=null;
  const plan=V.plan({source:{duration_s:11.9996875}},{sampling_fps:2,max_frames:15,end_s:12});
  const task={id:'task',source_id:'source',revision:0,config:{plan,question:'original question',mode:'frames',name:'clip.mp4',
    sampling:{segmented:true,sampling_fps:2,max_frames:15,end_s:12,continuity:true,sampling_strategy:'adaptive'}},
    state:{notes:[],times:[],empty_segments:0,phase:'observe'}};
  ui.context.StrataVideoTasks={token:()=> 'a'.repeat(64),call:async(path)=>path.endsWith('/list')?
    {tasks:[{...task,completed:0,phase:'observe'}]}:structuredClone(task)};
  vm.runInContext(source.slice(source.indexOf("if ($('video-task-refresh'))"),source.indexOf("$('video-mode').addEventListener")),ui.context);
  await ui.fields['video-task-refresh'].onclick();
  const row=ui.fields['video-task-list'].children[0];await row.children[1].onclick();
  assert.equal(ui.fields['input'].value,'original question');assert.equal(ui.fields['video-duration'].value,'12');
  assert.equal(ui.run('videoParametersChanged(attachments[0])'),false);
  assert.equal(ui.fields['video-fps'].disabled,true);
  assert.equal(ui.run('attachments[0].file'),undefined);
  assert.equal(ui.run('attachments[0].plan.end_s'),11.9996875);
});
test('source PTS uses exact count, keeps tail and scoped dialogue, refuses lost frames', async()=>{
  const times=[0,.015,.047,.122,.206,.254,.512,.993,1.1,1.43,11.5];
  const edges=[0,.164,1.0465,12], aim={start_s:0,end_s:12,sampling_strategy:'source',max_frames:4,sampling_fps:1};
  const p=V.plan({source:{duration_s:12,indexed_window_edges_s:edges,indexed_frame_count:11}},aim);
  assert.equal(p.estimated_frames,11);
  const byWindow=p.segments.map((seg,i)=>{
    let x=sample(seg);
    x.manifest.sampling.sampling_strategy='source';
    x.part.frames=times.slice(i*4,(i+1)*4).map((t,index)=>({index,source_timestamp_s:5+t}));
    return x;
  });
  const speech={contract_version:1,timeline:'input',status:'complete',cues:[
    {id:'first',text:'blue square',start_s:.04,end_s:.08},{id:'tail',text:'door opens',start_s:11.15,end_s:11.65}]};
  const seen=[];
  const run=(values)=>V.run({plan:p,first:values[0],sample:async s=>values[s.index],
    observe:async (data,s)=>{seen.push(S.evidence(speech,s.start_s,s.end_s,p.start_s));return 'sample '+s.index;},
    merge:async()=>{throw new Error('not needed')}});
  const checked=await run(byWindow);
  assert.equal(checked.coverage.sample_count,11);
  assert.equal(checked.coverage.last_sample_s,11.5);
  assert.match(seen[0],/first.*blue square/);
  assert.doesNotMatch(seen[1],/blue square|door opens/);
  assert.match(seen[2],/tail.*door opens/);
  let broken=structuredClone(byWindow);
  broken[2].part.frames.pop();
  await assert.rejects(run(broken), /原始帧数量/);
  broken=structuredClone(byWindow);broken[1].part.frames[1].source_timestamp_s=broken[1].part.frames[0].source_timestamp_s;
  await assert.rejects(run(broken), /时间戳无效/);
});

test('resuming rejects sorted timestamp evidence from the wrong window without resampling', async()=>{
  const p=V.plan({source:{duration_s:2,indexed_window_edges_s:[0,1,2],indexed_frame_count:4}},
    {sampling_strategy:'source',max_frames:2,sampling_fps:2});
  const notes=p.segments.map(s=>({start_s:s.start_s,end_s:s.end_s,frames:2,text:'already observed'}));
  const opts={plan:p,sample:async()=>{throw new Error('must not resample');},
    observe:async()=>{throw new Error('must not observe again');},merge:async()=> 'merged'};
  await assert.rejects(V.run({...opts,resume:{notes,times:[0,1.3,1.5,1.7]}}),/不属于对应视频分段/);
  const r=await V.run({...opts,resume:{notes,times:[-1e-12,.5,1,1.4]}});
  assert.equal(r.coverage.sample_count,4);
});

test('verbose valid summaries compact to a result without reobserving or losing the original notes', async()=>{
  const p=V.plan({source:{duration_s:4}},{sampling_fps:2,max_frames:2});
  const original='观察'.repeat(1500);let merged=0, usedExcerpts=false;
  const t=await V.run({plan:p,first:sample(p.segments[0]),sample:async s=>sample(s),
    observe:async()=>original,merge:async prompt=>{
      assert.ok(prompt.length<=6000);merged++;usedExcerpts||=prompt.includes('只保留首尾');
      return '汇总'.repeat(1500);
    }});
  assert.equal(merged,3);assert.ok(usedExcerpts);
  assert.equal(t.notes.length,4);assert.ok(t.notes.every(n=>n.text===original));
  assert.equal(t.coverage.analysis_completed,true);
});


function thirdAuditResumeUI(ui,task) {
  ui.context.document={createElement:()=>element()};
  ui.context.StrataVideoTasks={token:()=> 'a'.repeat(64),call:async(path,body)=>{
    if(path.endsWith('/list'))return {tasks:[{...task,completed:task.state.notes.length,phase:task.state.phase}]};
    if(path.endsWith('/checkpoint'))return {...task,revision:body.revision+1,state:structuredClone(body.state)};
    return structuredClone(task);
  }};
  vm.runInContext(source.slice(source.indexOf("if ($('video-task-refresh'))"),source.indexOf("$('video-mode').addEventListener")),ui.context);
  return (async()=>{await ui.fields['video-task-refresh'].onclick();await ui.fields['video-task-list'].children[0].children[1].onclick();})();
}
function thirdAuditTask(phase) {
  const plan=V.plan({source:{duration_s:4}},{sampling_fps:2,max_frames:4});
  const notes=phase==='complete'?plan.segments.map(s=>({start_s:s.start_s,end_s:s.end_s,frames:1,text:'saved visual'})):[];
  return {id:'task',source_id:'source',revision:7,
    config:{plan,question:'分析动作',mode:'frames',name:'clip.mp4',sampling:{segmented:true,sampling_fps:2,max_frames:4,end_s:4}},
    state:{notes,times:notes.map(n=>n.start_s),empty_segments:0,phase,...(phase==='complete'?{evidence:'observed saved evidence'}:{})}};
}
test('third audit opens a completed task even when decoding a frame would fail',async()=>{
  const ui=videoPage();installChat(ui);
  const task=thirdAuditTask('complete');const original=ui.context.fetch;
  ui.context.fetch=async(url,options)=>{
    if(url==='v1/video/sample'){ui.calls.push({url});return {ok:false,json:async()=>({error:{message:'decoder unavailable'}})};}
    return original(url,options);
  };
  await thirdAuditResumeUI(ui,task);
  assert.equal(ui.run('attachments.length'),1);
  await ui.run('send()');
  assert.equal(ui.calls.filter(c=>c.url==='v1/video/sample').length,0);
  assert.equal(ui.calls.filter(c=>c.body?.stream).length,1);
  assert.match(ui.calls.find(c=>c.body?.stream).body.messages[0].content,/observed saved evidence/);
});
test('third audit samples a zero-progress saved task only when Send starts analysis',async()=>{
  const ui=videoPage();installChat(ui);
  await thirdAuditResumeUI(ui,thirdAuditTask('observe'));
  assert.equal(ui.calls.filter(c=>c.url==='v1/video/sample').length,0);
  await ui.run('send()');
  assert.deepEqual(ui.calls.filter(c=>c.url==='v1/video/sample').map(c=>c.body.start_s),[0,2]);
  assert.equal(ui.calls.filter(c=>c.body?.stream).length,1);
});
test('third audit saves timed speech atomically at creation even if the task request is interrupted',async()=>{
  const ui=videoPage();
  ui.fields['video-processing'].value='segmented';ui.fields['video-duration'].value='2';
  await ui.run("addVideo({name:'timed.mp4',size:100})");
  ui.context.fixtureSpeech={contract_version:1,timeline:'input',status:'complete',source:'provided_subtitle',
    cues:[{id:'manual-1',start_s:.5,end_s:1.75,text:'留下原对白'}]};
  const seen=[];
  ui.context.StrataVideoTasks={token:()=> 'a'.repeat(64),call:async(path,value)=>{
    seen.push({path,value});
    throw new Error('response interrupted after create');
  }};
  await assert.rejects(ui.run("Object.assign(attachments[0],{speech:fixtureSpeech,source_id:'temp-source',save_progress:true}); analyzeVideoSegments(attachments[0],'分析动作',{model:'fixture'},new AbortController().signal,()=>{})"),/response interrupted/);
  assert.equal(seen.length,1);
  assert.equal(seen[0].path,'v1/video/tasks');
  assert.deepEqual(seen[0].value.initial_speech,ui.context.fixtureSpeech);
});
test('third audit truncated final SSE keeps observations and reports the answer was incomplete',async()=>{
  const ui=videoPage();installChat(ui);
  ui.fields['video-processing'].value='segmented';ui.fields['video-duration'].value='2';
  await ui.run("addVideo({name:'dropped-stream.mp4',size:100})");
  const original=ui.context.fetch;
  ui.context.fetch=async(url,options)=>{
    const body=JSON.parse(options.body);
    if(!body.stream)return original(url,options);
    ui.fields.pending={...element(),querySelector:()=>element()};
    ui.context.pending={mode:'queue',text:'wait for completion',images:[],videos:[],files:[]};
    let sent=false;
    return {ok:true,body:{getReader:()=>({read:async()=>{
      if(sent)return {done:true};sent=true;
      return {done:false,value:new TextEncoder().encode('data: {"choices":[{"delta":{"content":"收到一半"}}]}\n\n')};
    }})}};
  };
  await ui.run('send()');
  assert.equal(ui.context.pending?.text,'wait for completion');
  assert.equal(ui.context.messages.length,2);
  const reply=ui.context.messages.at(-1);
  assert.match(reply.text,/收到一半/);
  assert.match(reply.text,/最终回答连接中断/);
  assert.match(reply.text,/动作证据/);
  assert.match(ui.context.messages[0].videoEvidence,/动作证据/);
});

test('fourth audit save progress from quick overview creates a real resumable plan',async()=>{
  const ui=reusableVideoPage(), saved=[];
  ui.fields['video-save-progress'].checked=true;
  await ui.run("addVideo({name:'save-from-quick.mp4',size:100})");
  assert.ok(ui.run('attachments[0].plan.segments.length')>0,'save progress must not silently remain a single-shot request');
  const base=ui.context.StrataVideoTasks.call;
  let task;
  ui.context.StrataVideoTasks.call=async(path,value,...others)=>{
    if(path==='v1/video/tasks'){
      saved.push(value);
      return task={id:'fixture-task',revision:0,state:{notes:[],times:[],phase:'observe',empty_segments:0}};
    }
    if(path==='v1/video/tasks/checkpoint')return task={...task,revision:task.revision+1,state:structuredClone(value.state)};
    return base(path,value,...others);
  };
  const answer=await ui.run("analyzeVideoSegments(attachments[0],'save me',{model:'fixture'},new AbortController().signal,()=>{})");
  assert.equal(saved.length,1);
  assert.equal(task.state.phase,'complete');
  assert.equal(answer.coverage.window_end_s,12);
});
test('fourth audit successful restore clears an unrelated failed upload so Send works',async()=>{
  const ui=videoPage();installChat(ui);
  await ui.run("addVideo({name:'too-big.mp4',size:129*1024**2})");
  assert.match(ui.run('videoUploadError'),/128 MiB/);
  await thirdAuditResumeUI(ui,thirdAuditTask('complete'));
  assert.equal(ui.run('videoUploadError'),'');
  await ui.run('send()');
  assert.ok(ui.calls.find(c=>c.body?.stream));
});
test('fourth audit later saved-task selection wins if the old reply arrives last',async()=>{
  const ui=videoPage();installChat(ui);ui.context.document={createElement:()=>element()};
  const first=thirdAuditTask('complete'), second=thirdAuditTask('complete');
  first.id='older-selection';first.config.name='first.mp4';
  second.id='latest-selection';second.config.name='second.mp4';
  const pending=new Map();
  ui.context.StrataVideoTasks={call:async(path,value)=>{
    if(path.endsWith('/list'))return {tasks:[first,second].map(t=>({...t,completed:t.state.notes.length,phase:'complete'}))};
    return new Promise(resolve=>pending.set(value.id,resolve));
  }};
  vm.runInContext(source.slice(source.indexOf("if ($('video-task-refresh'))"),source.indexOf("$('video-mode').addEventListener")),ui.context);
  await ui.fields['video-task-refresh'].onclick();
  const rows=ui.fields['video-task-list'].children;
  const firstClick=rows[0].children[1].onclick(),secondClick=rows[1].children[1].onclick();
  pending.get(second.id)(second);await secondClick;
  pending.get(first.id)(first);await firstClick;
  assert.deepEqual(Array.from(ui.run('attachments.map(a=>a.task.id)')),[second.id]);
});
test('fourth audit restore does not discard a new video while the file is sampling',async()=>{
  const ui=videoPage();installChat(ui);
  ui.run("attachments.push({kind:'video_pending',name:'current-upload.mp4',controller:new AbortController()})");
  await thirdAuditResumeUI(ui,thirdAuditTask('complete'));
  assert.deepEqual(Array.from(ui.run('attachments.map(a=>a.name)')),['current-upload.mp4']);
  assert.ok(ui.notices.some(n=>n[0]==='warn'));
});
test('fourth audit completed ASR clears the pending status poll',async()=>{
  const ui=videoPage();const pending=new Map(),cleared=[];
  ui.context.setTimeout=fn=>{const token=pending.size+1;pending.set(token,fn);return token;};
  ui.context.clearTimeout=token=>{cleared.push(token);pending.delete(token);};
  const original=ui.context.fetch;let publish;
  ui.context.fetch=async(url,options)=>{
    if(url!=='v1/video/transcribe')return original(url,options);
    return new Promise(resolve=>{publish=resolve;});
  };
  const answer=ui.run("prepareVideoSpeech({encoded:'bytes',plan:{start_s:0,end_s:2}},new AbortController().signal,()=>{})");
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(pending.size,1);
  const stale=pending.values().next().value;
  publish({ok:true,json:async()=>({contract_version:1,timeline:'input',status:'no_speech',cues:[]})});
  await answer;
  assert.equal(cleared.length,1);
  await stale();
  assert.equal(ui.calls.filter(c=>c.url==='v1/asr/status').length,1);
});

test('fourth boundary quick preset or explicit single mode opts out of previously enabled saving',()=>{
  const ui=videoPage();
  ui.fields['video-save-progress'].checked=true;
  ui.fields['video-save-progress'].onchange();
  assert.equal(ui.fields['video-processing'].value,'segmented');
  assert.equal(ui.run('videoSamplingOptions().segmented'),true);
  ui.fields['video-preset'].value='8';
  ui.fields['video-preset'].onchange();
  assert.equal(ui.fields['video-processing'].value,'single');
  assert.equal(ui.fields['video-save-progress'].checked,false);
  assert.equal(ui.run('videoSamplingOptions().segmented'),undefined);
  ui.fields['video-save-progress'].checked=true;
  ui.fields['video-save-progress'].onchange();
  ui.fields['video-processing'].value='single';
  ui.fields['video-processing'].onchange();
  assert.equal(ui.fields['video-save-progress'].checked,false);
});
test('fourth boundary a pending restore leaves video attached after a slow response',async()=>{
  for(const race of ['a file was added','a message started generating']){
    const ui=videoPage();installChat(ui);ui.context.document={createElement:()=>element()};
    const task=thirdAuditTask('complete');let deliver;
    ui.context.StrataVideoTasks={call:async(path)=>path.endsWith('/list')?
      {tasks:[{...task,completed:task.state.notes.length,phase:'complete'}]}:
      new Promise(resolve=>{deliver=resolve;})};
    vm.runInContext(source.slice(source.indexOf("if ($('video-task-refresh'))"),source.indexOf("$('video-mode').addEventListener")),ui.context);
    await ui.fields['video-task-refresh'].onclick();
    const restoring=ui.fields['video-task-list'].children[0].children[1].onclick();
    if(race==='a file was added')ui.run("attachments.push({kind:'video',name:'keep.mp4'})");
    else ui.context.busy={controller:new AbortController()};
    deliver(task);await restoring;
    assert.equal(ui.run('attachments.some(a=>!!a.task)'),false,race);
    if(race==='a file was added')assert.equal(ui.run('attachments[0].name'),'keep.mp4');
  }
});
test('fourth boundary stopping ASR clears the watcher and never sends delayed status',async()=>{
  const ui=videoPage();let timer,cleared=0;
  ui.context.setTimeout=fn=>{timer=fn;return 42;};
  ui.context.clearTimeout=id=>{if(id===42)cleared++;};
  const original=ui.context.fetch;
  ui.context.fetch=async(url,options)=>url==='v1/video/transcribe'?
    new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')),{once:true})):
    original(url,options);
  ui.context.signalOwner=new AbortController();
  const answer=ui.run("prepareVideoSpeech({encoded:'bytes',plan:{start_s:0,end_s:2}},signalOwner.signal,()=>{})");
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(typeof timer,'function');
  ui.context.signalOwner.abort();
  await assert.rejects(answer,{name:'AbortError'});
  assert.equal(cleared,1);
  await timer();
  assert.equal(ui.calls.filter(c=>c.url==='v1/asr/status').length,1);
});

test('a rejected segmented video plus image is not consumed by Queue or Interrupt',async()=>{
  for (const mode of ['queue','interject']) {
    const ui=videoPage();installChat(ui);
    ui.fields['video-processing'].value='segmented';
    await ui.run("addVideo({name:'clip.mp4',size:100})");
    ui.context.settings.whileBusy=mode;
    await ui.run("renderPending=()=>{};attachments.push({kind:'image',name:'still',url:'data:x'});busy={msg:{},controller:new AbortController()};send()");
    assert.equal(ui.run('pending'),null);
    assert.equal(ui.run('busy.controller.signal.aborted'),false);
    assert.equal(ui.run('attachments.length'),2);
    assert.equal(ui.fields.input.value,'分析动作');
  }
});

test('a queued video owns the only video slot until it is taken back',async()=>{
  const ui=videoPage();installChat(ui);
  await ui.run("addVideo({name:'one.mp4',size:100})");
  await ui.run("renderPending=()=>{};renderAttachments=updateVideoSampling;settings.whileBusy='queue';busy={msg:{}};send()");
  assert.equal(ui.run('pending.videos.length'),1);
  await ui.run("busy=null;updateVideoSampling();addVideo({name:'two.mp4',size:100})");
  assert.equal(ui.fields['video-mode'].disabled,true);
  assert.equal(ui.run('attachments.length'),0);
  ui.run('releasePending()');
  assert.equal(ui.run('attachments.length'),1);
  assert.equal(ui.run('attachments[0].name'),'one.mp4');
  assert.equal(ui.fields['video-mode'].disabled,false);
});

test('a waiting message after Stop cannot auto-send behind an unrelated question',async()=>{
  const ui=videoPage();installChat(ui);
  const zh=require('../serve/web/locales/zh.json');
  ui.context.tr=(key,fallback)=>zh[key]||fallback;
  await ui.run("renderPending=()=>{};pending={mode:'queue',text:'wait',images:[],videos:[],files:[]};send()");
  assert.equal(ui.calls.length,0);
  assert.equal(ui.notices.at(-1)[2],zh['hist.pendingFirstText']);
  assert.equal(ui.run('pending.text'),'wait');
  assert.equal(ui.fields.input.value,'分析动作');
});

test('edits or new attachments during resampling never submit or clear the draft',async()=>{
  for (const edit of ['text','file']) {
    const ui=videoPage();installChat(ui);
    await ui.run("addVideo({name:'clip.mp4',size:100})");
    ui.fields['video-fps'].value=2;
    let release,notify;
    const started=new Promise(r=>notify=r),wait=new Promise(r=>release=r),fn=ui.context.fetch;
    ui.context.fetch=async(url,options)=>{if(url==='v1/video/sample'){notify();await wait;}return fn(url,options);};
    const job=ui.run('send()');await started;
    if(edit==='text')ui.fields.input.value='edited';
    else ui.run("attachments.push({kind:'file',name:'fresh.txt',text:'fresh'})");
    release();await job;
    assert.equal(ui.calls.filter(c=>c.body?.stream).length,0);
    assert.equal(ui.fields.input.value,edit==='text'?'edited':'分析动作');
    assert.equal(ui.run('attachments.length'),edit==='text'?1:2);
    assert.equal(ui.run('busy'),null);
    await ui.run('send()');
    assert.equal(ui.calls.filter(c=>c.body?.stream).length,1);
  }
});

test('unread attachments block send; removal, read errors and late callbacks are safe',async()=>{
  const ui=videoPage();installChat(ui);
  const readers=[];
  ui.context.FileReader=class {readAsDataURL(){readers.push(this);}readAsText(){readers.push(this);}abort(){}};
  ui.run(source.slice(source.indexOf('const TEXT_EXT ='),source.indexOf('let videoFrameLimit =')));
  ui.run(source.slice(source.indexOf('function isTextFile('),source.indexOf("if ($('video-task-refresh'))"))+
    source.slice(source.indexOf('function addFiles('),source.indexOf('function fileBlock(f)')));
  await ui.run("addFiles([{name:'a.png',size:8,type:'image/png'},{name:'b.txt',size:8,type:'text/plain'}]);send()");
  assert.equal(ui.calls.length,0);
  assert.equal(ui.run('attachments.length'),2);
  ui.run('attachments.splice(0,1)');
  readers[0].result='data:image/png;base64,abc';readers[0].onload();
  assert.equal(ui.run('attachments.length'),1);
  readers[1].onerror();
  await ui.run('send()');
  assert.equal(ui.run('attachments[0].kind'),'file_error');
  assert.equal(ui.calls.length,0);
  ui.run("attachments=[];addFiles([{name:'bad.txt',size:8,type:'text/plain'}])");
  readers[2].result='binary'+String.fromCharCode(0);readers[2].onload();
  assert.equal(ui.run('attachments[0].kind'),'file_error');
  assert.equal(ui.fields.input.value,'分析动作');
});

test('fifth audit Stop during automatic resampling retains the prior attachment for another try',async()=>{
  const ui=videoPage(),original=ui.context.fetch;
  await ui.run("addVideo({name:'stop-keeps-original.mp4',size:100})");
  const initial=ui.run('attachments[0]');
  ui.fields['video-processing'].value='segmented';
  ui.fields['video-duration'].value='6';
  let processing;const started=new Promise(resolve=>{processing=resolve;});
  ui.context.fetch=async(url,options)=>{
    if(url!=='v1/video/sample')return original(url,options);
    processing();
    return new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')),{once:true}));
  };
  const stop=ui.context.fixtureAbort=new AbortController();
  const resample=ui.run('synchronizePendingVideo(fixtureAbort.signal)');
  await started;stop.abort();
  await assert.rejects(resample,{name:'AbortError'});
  assert.equal(ui.run('attachments[0]'),initial);
  assert.equal(ui.run('videoParametersChanged(attachments[0])'),true);
  assert.equal(ui.run('videoUploadError'),'');
  ui.context.fetch=original;
  await ui.run('synchronizePendingVideo(new AbortController().signal)');
  assert.equal(ui.run('attachments[0].plan.end_s'),6);
});
test('fifth audit delayed failure from removed upload cannot poison a new video',async()=>{
  const ui=videoPage(),original=ui.context.fetch;
  let resolveOld,enter;const started=new Promise(resolve=>{enter=resolve;});
  ui.context.fetch=async(url,options)=>{
    if(url!=='v1/video/sample'||resolveOld)return original(url,options);
    return new Promise(resolve=>{resolveOld=resolve;enter();});
  };
  const pending=ui.run("addVideo({name:'remove-before-return.mp4',size:100})");
  await started;
  ui.run('attachments[0].controller.abort();attachments.splice(0,1)');
  await ui.run("addVideo({name:'new-valid-video.mp4',size:100})");
  resolveOld({ok:false,json:async()=>({error:{message:'late error from old upload'}})});
  await pending;
  assert.equal(ui.run('attachments[0].name'),'new-valid-video.mp4');
  assert.equal(ui.run('videoUploadError'),'');
});
test('fifth audit continuity needs no second decode of a window known to be empty',async()=>{
  const p=V.plan({source:{duration_s:3}},{sampling_fps:2,max_frames:2});
  const gap=sample(p.segments[1],3);gap.part=null;gap.empty_segment=true;gap.manifest.frames=[];gap.manifest.coverage.sample_count=0;
  const loaded=[],bridges=[];
  const result=await V.run({plan:p,first:sample(p.segments[0],3),continuity:true,
    sample:async s=>{loaded.push(s.index);return s.index===1?gap:sample(s,3);},
    observe:async v=>{bridges.push(v.bridge_frame);return 'visible only';},merge:async()=> 'compact'});
  assert.deepEqual(loaded,[1,2]);
  assert.deepEqual(bridges,[null,null]);
  assert.equal(result.coverage.completed_segments,3);
  assert.equal(result.coverage.empty_segments,1);
});
test('fifth audit resumable dialogue reduction does not repeat accepted pairs after cancellation',async()=>{
  const ui=reusableVideoPage(),calls=[];let task,interrupt=true,attempts=0;
  ui.fields['video-processing'].value='segmented';
  ui.fields['video-duration'].value='2';
  await ui.run("addVideo({name:'long-dialogue.mp4',size:100})");
  ui.context.speechFixture={contract_version:1,timeline:'input',status:'complete',
    cues:Array.from({length:4},(_,i)=>({id:'cue-'+i,text:'人'.repeat(4250),start_s:i*.25,end_s:i*.25+.2}))};
  ui.run('Object.assign(attachments[0],{speech:speechFixture,save_progress:true})');
  const call=ui.context.StrataVideoTasks.call;
  ui.context.StrataVideoTasks.call=async(path,value,...others)=>{
    if(path==='v1/video/tasks')return task={id:'saved-fusion',revision:0,config:value.config,state:{
      notes:[],times:[],empty_segments:0,phase:'observe',speech:structuredClone(value.initial_speech)}};
    if(path==='v1/video/tasks/checkpoint')return task={...task,revision:task.revision+1,state:structuredClone(value.state)};
    return call(path,value,...others);
  };
  const fetch=ui.context.fetch;
  ui.context.fetch=async(url,options)=>{
    if(url!=='v1/chat/completions')return fetch(url,options);
    const content=JSON.parse(options.body).messages[0].content;
    let text='observation';
    if(typeof content==='string'&&content.startsWith('结合视频观察与这组对白'))text='融合'+content.match(/cue-\d/)[0]+'句'.repeat(2990);
    if(typeof content==='string'&&content.startsWith('压缩音画证据')){
      const pair=content.match(/cue-\d/g).join('+');calls.push(pair);attempts++;
      if(interrupt && attempts===2)throw new DOMException('Cancelled','AbortError');
      text='短汇总 '+pair;
    }
    return {ok:true,json:async()=>({choices:[{finish_reason:'stop',message:{content:text}}]})};
  };
  const execute=()=>ui.run("analyzeVideoSegments(attachments[0],'分析对白',{model:'fixture'},new AbortController().signal,()=>{})");
  await assert.rejects(execute(),{name:'AbortError'});
  interrupt=false;
  const outcome=await execute();
  assert.deepEqual(calls,['cue-0+cue-1','cue-2+cue-3','cue-2+cue-3']);
  assert.match(outcome.evidence,/短汇总 cue-0\+cue-1/);
  assert.match(outcome.evidence,/短汇总 cue-2\+cue-3/);
  assert.equal(task.state.phase,'complete');
  assert.equal(task.state.fusion_reduce,undefined);
});

test('fifth boundary true resume reuses exactly one genuine adjacent frame',async()=>{
  const p=V.plan({source:{duration_s:3}},{sampling_fps:2,max_frames:2});
  const notes=[{start_s:0,end_s:1,frames:2,text:'prior measurement'}], loaded=[], bridges=[];
  const result=await V.run({plan:p,continuity:true,
    resume:{notes,times:[0,.5],empty_segments:0,phase:'observe'},
    sample:async s=>{loaded.push(s.index);return sample(s,3);},
    observe:async v=>{bridges.push(v.bridge_frame?.source_timestamp_s);return 'later frames';},merge:async()=> 'compact'});
  assert.deepEqual(loaded,[1,0,2]);
  assert.deepEqual(bridges,[5.5,6.5]);
  assert.equal(result.coverage.sample_count,6);
});
test('fifth boundary Stop with a late successful response cannot leave a phantom pending chip',async()=>{
  const ui=videoPage(),original=ui.context.fetch;
  await ui.run("addVideo({name:'slow-success.mp4',size:100})");
  const initial=ui.run('attachments[0]');
  ui.fields['video-duration'].value='3';
  let ready, deliver;
  const started=new Promise(resolve=>{ready=resolve;});
  ui.context.fetch=async(url,options)=>{
    if(url!=='v1/video/sample')return original(url,options);
    return new Promise(resolve=>{deliver=async()=>resolve(await original(url,options));ready();});
  };
  const stop=ui.context.fixtureAbort=new AbortController();
  const job=ui.run('synchronizePendingVideo(fixtureAbort.signal)');
  await started;stop.abort(); await deliver();
  await assert.rejects(job,{name:'AbortError'});
  assert.equal(ui.run('attachments[0]'),initial);
  assert.equal(ui.run("attachments.some(a=>a.kind==='video_pending')"),false);
});

test('sixth audit browser SRT preserves a nonempty grid interval within one day',()=>{
  const make=(timeline,cues)=>({contract_version:1,timeline,status:'complete',cues});
  const a=S.srt(make('input',[{id:'short',start_s:.0001,end_s:.0002,text:'短句'}]));
  assert.match(a,/00:00:00,000 --> 00:00:00,001/);
  const b=S.srt(make('selected_window',[
    {id:'tail',start_s:0,end_s:.01,text:'保留在时间边界以内'},
    {id:'outside',start_s:.1,end_s:.2,text:'已经完全越界'}]),86399.9997);
  assert.match(b,/23:59:59,999 --> 24:00:00,000/);
  assert.doesNotMatch(b,/完全越界/);
});
test('sixth audit restored task uses saved speech without changing the next video ASR preference',async()=>{
  const ui=videoPage();installChat(ui);
  const task=thirdAuditTask('complete');
  task.config.asr=true;
  task.state.speech={contract_version:1,timeline:'input',status:'complete',source:'provided_subtitle',
    cues:[{id:'saved-dialogue',start_s:.1,end_s:.6,text:'人工字幕'}]};
  task.state.evidence='保存的音画证据：人工字幕';
  assert.equal(ui.fields['video-asr-enabled'].checked,false);
  await thirdAuditResumeUI(ui,task);
  assert.equal(ui.fields['video-asr-enabled'].checked,false,'restoring manual subtitles must not opt into automatic ASR');
  await ui.run('send()');
  const final=ui.calls.find(c=>c.body?.stream);
  assert.match(JSON.stringify(final.body.messages),/人工字幕/);
  assert.match(final.body.messages.at(-1).content,/引用对白ID/);
  assert.ok(!ui.calls.some(c=>c.url==='v1/video/transcribe'));
});
test('sixth audit absent or out-of-window speech does not ask the model for nonexistent dialogue IDs',async()=>{
  for(const scenario of ['no_track','out_of_window']){
    const ui=videoPage();installChat(ui);
    ui.fields['video-processing'].value='segmented';ui.fields['video-duration'].value='2';
    ui.fields['video-asr-enabled'].checked=true;
    const base=ui.context.fetch;
    ui.context.fetch=async(url,options)=>url==='v1/video/transcribe'?
      {ok:true,json:async()=>({contract_version:1,timeline:'input',status:scenario==='no_track'?'no_track':'complete',
        cues:scenario==='no_track'?[]:[{id:'other-cue',start_s:5,end_s:6,text:'窗口外对白'}]})}:
      base(url,options.body?options:{...options,body:'{}'});
    await ui.run("addVideo({name:'no-aligned-speech.mp4',size:100})");
    await ui.run('send()');
    const final=ui.calls.find(c=>c.body?.stream);
    assert.ok(final);
    assert.doesNotMatch(final.body.messages.at(-1).content,/引用对白ID/);
    assert.match(final.body.messages.at(-1).content,/没有可用对白/);
    assert.doesNotMatch(JSON.stringify(final.body.messages),/窗口外对白|other-cue/);
  }
});

test('sixth boundary restoring visual-only task preserves user default but does not start ASR',async()=>{
  const ui=videoPage();installChat(ui);
  const task=thirdAuditTask('complete');task.config.asr=false;
  ui.fields['video-asr-enabled'].checked=true;
  await thirdAuditResumeUI(ui,task);
  assert.equal(ui.fields['video-asr-enabled'].checked,true);
  await ui.run('send()');
  assert.equal(ui.calls.filter(c=>c.url==='v1/video/transcribe').length,0);
  assert.ok(ui.calls.find(c=>c.body?.stream));
  assert.equal(ui.fields['video-asr-enabled'].checked,true);
});

test('seventh audit setup keeps valid loopback and LAN API addresses on default HTTP port',()=>{
  const ui=setupPage();
  ui.run("render({...state, defaults:{...state.defaults,port:80},chat_url:'http://127.0.0.1:80/',api_connection:{model_id:'local-id',base_url:'http://127.0.0.1:80/v1',api_key_required:true,lan_base_urls:['http://192.168.0.9:80/v1','http://192.168.0.9:8080/v1','http://8.8.8.8:80/v1']}})");
  assert.equal(ui.nodes['api-connection'].hidden,false);
  assert.equal(ui.nodes['api-base-url'].value,'http://127.0.0.1/v1');
  assert.equal(ui.nodes['lan-base-url'].value,'http://192.168.0.9:80/v1');
  assert.equal(ui.nodes['api-model-id'].value,'local-id');
  assert.equal(ui.nodes['enter-chat'].hidden,false);
});
test('seventh audit polling follows confirmed scope from another tab without replacing a local edit',()=>{
  const ui=setupPage();
  ui.run("render({...state,network:{scope:'lan',api_key_configured:true}})");
  assert.equal(ui.nodes['api-scope'].value,'lan');
  assert.equal(ui.nodes['clear-network-key'].disabled,true);
  ui.nodes['api-scope'].value='local';
  ui.run("render({...state,network:{scope:'lan',api_key_configured:true}})");
  assert.equal(ui.nodes['api-scope'].value,'local');
  assert.equal(ui.nodes['clear-network-key'].disabled,false);
});
test('seventh audit older model check cannot erase a newer result for the same folder',async()=>{
  const ui=setupPage(),queued=[];
  ui.nodes['model-path'].value='F:/fixtures/folder';
  ui.context.fetch=async(path,options)=>new Promise(resolve=>queued.push({path,options,resolve}));
  const earlier=ui.run('check()'),latest=ui.run('check()');
  assert.equal(queued.length,2);
  queued[1].resolve({ok:true,json:async()=>({model:{label:'Latest result',family:'qwen',api_model_id:'current-id',path:'F:/fixtures/folder'}})});
  await latest;
  queued[0].resolve({ok:false,json:async()=>({error:'Stale lookup error'})});
  await earlier;
  assert.equal(ui.nodes['checked-api-model-id'].value,'current-id');
  assert.equal(ui.nodes['checked-api-model'].hidden,false);
  assert.equal(ui.nodes['error-box'].hidden,true);
});
test('seventh audit status poll begun before update cannot re-enable its controls after acceptance',async()=>{
  const ui=setupPage();
  ui.context.setTimeout=()=>1;ui.context.clearTimeout=()=>{};
  ui.run("render({...state,update:{state:'ready',supported:true,available:true,message:'Available'}})");
  const snapshot=JSON.parse(ui.run('JSON.stringify(state)'));
  let releasePoll,releaseUpdate;
  ui.context.fetch=async path=>new Promise(resolve=>{
    if(path==='/api/status')releasePoll=resolve;
    else if(path==='/api/update/start')releaseUpdate=resolve;
    else throw Error(path);
  });
  const polling=ui.run('poll()');
  const command=ui.nodes['update-start'].onclick();
  assert.equal(ui.nodes['update-start'].disabled,true);
  releaseUpdate({ok:true,json:async()=>({accepted:true})});
  await command;
  releasePoll({ok:true,json:async()=>snapshot});
  await polling;
  assert.equal(ui.nodes['update-start'].disabled,true);
  assert.equal(ui.nodes['status-badge'].dataset.state,'updating');
});

test('seventh boundary an in-flight stale poll does not unlock update, but an explicit rejection does',async()=>{
  const ui=setupPage();
  ui.context.setTimeout=()=>1;ui.context.clearTimeout=()=>{};
  ui.run("render({...state,update:{state:'ready',supported:true,available:true,message:'Available'}})");
  const snapshot=JSON.parse(ui.run('JSON.stringify(state)'));
  let givePoll,givePost,posts=0;
  ui.context.fetch=async path=>new Promise(resolve=>{
    if(path==='/api/status')givePoll=resolve;
    else if(path==='/api/update/start'){posts++;givePost=resolve;}
    else throw Error(path);
  });
  const update=ui.nodes['update-start'].onclick();
  const poll=ui.run('poll()');
  givePoll({ok:true,json:async()=>snapshot});await poll;
  assert.equal(ui.nodes['update-start'].disabled,true);
  await ui.nodes['update-start'].onclick();
  assert.equal(posts,1);
  givePost({ok:false,json:async()=>({error:'fixture update refused'})});await update;
  assert.equal(ui.nodes['update-start'].disabled,false);
  assert.match(ui.nodes['error-detail'].textContent,/update refused/);
});
test('seventh boundary changing a directory away and back cannot revive an old pending check',async()=>{
  const ui=setupPage();
  ui.nodes['model-path'].value='F:/pending';
  const jobs=[];
  ui.context.fetch=async()=>new Promise(resolve=>jobs.push(resolve));
  const old=ui.run('check()');
  ui.nodes['model-path'].value='F:/other';ui.nodes['model-path'].oninput();
  ui.nodes['model-path'].value='F:/pending';ui.nodes['model-path'].oninput();
  jobs.shift()({ok:true,json:async()=>({model:{label:'Stale',family:'qwen',api_model_id:'older-id',path:'F:/pending'}})});
  await old;
  assert.equal(ui.nodes['checked-api-model'].hidden,true);
  const now=ui.run('check()');
  jobs.shift()({ok:true,json:async()=>({model:{label:'Current',family:'qwen',api_model_id:'new-id',path:'F:/pending'}})});
  await now;
  assert.equal(ui.nodes['checked-api-model-id'].value,'new-id');
});

test('tenth audit a failed model switch never redirects into a previous model later',async()=>{
  const ui=setupPage();ui.nodes['model-path'].value='E:\\new';
  await ui.run('importSelectedModel()');
  assert.equal(ui.navigations.length,0);
  ui.run("render({...state,job:{state:'ready',message:'原模型已恢复',error:'新模型没有启动'}})");
  assert.equal(ui.nodes['error-box'].hidden,false);
  assert.equal(ui.nodes['enter-chat'].hidden,false);
  assert.equal(ui.navigations.length,0);
  ui.run("render({...state,job:{state:'starting',message:'正在应用网络设置'}})");
  ui.run("render({...state,job:{state:'ready',message:'网络设置已保存'}})");
  assert.equal(ui.navigations.length,0,'unrelated readiness cannot reuse a failed switch');
  // A new explicit request still navigates on success.
  await ui.nodes.start.onclick();
  ui.run("render({...state,job:{state:'ready',message:'启动正常'}})");
  assert.equal(ui.navigations.length,1);
});

function eleventhAuditTaskPanel(ui, call) {
  ui.context.document={createElement:()=>element()};
  ui.context.StrataVideoTasks={token:()=> 'a'.repeat(64),call};
  ui.run(source.slice(source.indexOf("if ($('video-task-refresh'))"),source.indexOf("$('video-mode').addEventListener")));
  return ui.fields['video-task-refresh'].onclick;
}

test('eleventh audit only the newest saved task refresh can render its rows',async()=>{
  const ui=videoPage();installChat(ui);
  const queued=[], older=thirdAuditTask('complete'), newest=thirdAuditTask('observe');
  older.config.name='old-list.mp4'; newest.config.name='new-list.mp4';
  const refresh=eleventhAuditTaskPanel(ui,()=>new Promise(resolve=>queued.push(resolve)));
  const first=refresh(), second=refresh();
  queued[1]({tasks:[{...newest,completed:0,phase:'observe'}]});await second;
  queued[0]({tasks:[{...older,completed:2,phase:'complete'}]});await first;
  const rows=ui.fields['video-task-list'].children;
  assert.equal(rows.length,1);
  assert.match(rows[0].children[0].textContent,/new-list\.mp4/);
});

test('eleventh audit clearing a saved task beats its delayed restore response',async()=>{
  const ui=videoPage();installChat(ui);
  const task=thirdAuditTask('complete');let deliver;const paths=[];
  const refresh=eleventhAuditTaskPanel(ui,async path=>{
    paths.push(path);
    if(path.endsWith('/list'))return {tasks:[{...task,completed:2,phase:'complete'}]};
    if(path.endsWith('/delete'))return {deleted:true};
    if(path.endsWith('/get'))return new Promise(resolve=>deliver=resolve);
    throw Error(path);
  });
  await refresh();
  const row=ui.fields['video-task-list'].children[0], restoring=row.children[1].onclick();
  await row.children[2].onclick();
  deliver(task);await restoring;
  assert.deepEqual(paths,['v1/video/tasks/list','v1/video/tasks/get','v1/video/tasks/delete']);
  assert.equal(ui.run('attachments.length'),0);
});

test('taking back an interjection cancels its deferred tool interruption',async()=>{
  for(const mode of ['queue','interject']){
    const ui=videoPage();installChat(ui);ui.context.settings.whileBusy=mode;
    ui.run("renderPending=()=>{};busy={msg:{tools:[{state:'running'}]},cut:false,cutAfterTool:false}");
    await ui.run('send()');
    if(mode==='queue')ui.run('pendingNow()');
    assert.equal(ui.run('busy.cutAfterTool'),true);
    ui.run('releasePending()');
    assert.equal(ui.run('busy.cutAfterTool'),false);
    assert.equal(ui.run('pending'),null);
    assert.equal(ui.fields.input.value,'分析动作');
  }
});

test('a broken ordinary stream keeps partial text and waits for explicit queue handling',async()=>{
  for(const ending of ['eof','throw','done','finish','tail']){
    const ui=videoPage();installChat(ui);ui.run("renderPending=()=>{}");
    let calls=0;
    ui.context.fetch=async()=>{
      if(++calls===1)ui.context.pending={mode:'queue',text:'next',images:[],files:[],videos:[]};
      let sent=false;
      return {ok:true,body:{getReader:()=>({read:async()=>{
        if(sent){if(ending==='throw')throw Error('connection lost');return {done:true};}
        sent=true;
        const finish_reason=ending==='finish'?'stop':null;
        const text='data: '+JSON.stringify({choices:[{delta:{content:'kept'},finish_reason}]})+'\n\n'+
          (ending==='done'?'data: [DONE]\n\n':ending==='tail'?'data: [DONE]':'');
        return {done:false,value:new TextEncoder().encode(text)};
      }})}};
    };
    await ui.run('send()');await new Promise(r=>setImmediate(r));
    const msg=ui.context.messages[1],cut=ending==='eof'||ending==='throw';
    assert.equal(calls,cut?1:2,ending);
    assert.equal(ui.context.pending?.text,cut?'next':undefined);
    assert.equal(msg.text,'kept');
    assert.equal(!!msg.error,false);
    assert.equal(!!msg.incomplete,cut);
    if(cut)assert.match(msg.meta,/未完成/);
  }
});

test('an SSE error after text leaves the partial reply visible with its reason',async()=>{
  const ui=videoPage();installChat(ui);ui.run('renderPending=()=>{}');
  const data='data: {"choices":[{"delta":{"content":"kept"}}]}\n\ndata: {"error":{"message":"engine stopped"}}\n\ndata: [DONE]\n\n';
  let calls=0;
  ui.context.fetch=async()=>{
    if (++calls===1) ui.context.pending={mode:'queue',text:'next',images:[],files:[],videos:[]};
    return {ok:true,body:new ReadableStream({start(c){c.enqueue(new TextEncoder().encode(data));c.close();}})};
  };
  await ui.run('send()');await new Promise(r=>setImmediate(r));
  const msg=ui.context.messages[1];
  assert.equal(msg.text,'kept');
  assert.equal(!!msg.error,false);
  assert.equal(msg.incomplete,true);
  assert.match(msg.meta,/engine stopped/);
  assert.equal(calls,1);
  assert.equal(ui.context.pending.text,'next');
});

test('resume rejects a new question or file before clearing the draft or parking it',async()=>{
  for(const edit of ['question','file','interject']){
    const ui=videoPage();installChat(ui);
    await thirdAuditResumeUI(ui,thirdAuditTask('complete'));
    if(edit==='file')ui.run("attachments.push({kind:'file',name:'notes.txt',text:'extra'})");
    else ui.fields.input.value='new question';
    if(edit==='interject')ui.run("settings.whileBusy='interject';busy={msg:{},cut:false,controller:new AbortController()}");
    const draft=ui.fields.input.value;
    await ui.run('send()');
    assert.equal(ui.fields.input.value,draft);
    assert.equal(ui.run('attachments.length'),edit==='file'?2:1);
    assert.equal(ui.context.messages.length,0);
    assert.equal(ui.context.pending,null);
    assert.equal(ui.calls.length,0);
    if(edit==='interject')assert.equal(ui.context.busy.cut,false);
  }
});

test('empty segmented final answer is a retryable failure, not a finished queue turn',async()=>{
  for(const delta of [null,{reasoning_content:'thinking'},{content:'complete'}]){
    const ui=videoPage();installChat(ui);ui.run('renderPending=()=>{}');
    await thirdAuditResumeUI(ui,thirdAuditTask('complete'));
    let calls=0;
    ui.context.fetch=async()=>{
      if(++calls===1)ui.context.pending={mode:'queue',text:'next',images:[],files:[],videos:[]};
      const data=(delta?'data: '+JSON.stringify({choices:[{delta,finish_reason:'stop'}]})+'\n\n':'')+'data: [DONE]\n\n';
      return {ok:true,body:new ReadableStream({start(c){c.enqueue(new TextEncoder().encode(data));c.close();}})};
    };
    await ui.run('send()');await new Promise(r=>setImmediate(r));
    const m=ui.context.messages[1];
    assert.doesNotMatch(m.meta||'',/正在生成/);
    assert.equal(calls,delta?.content?2:1);
    if(delta?.content)assert.equal(m.text,'complete');
    else {
      assert.match(m.text,/视频分析未完成.*没有正文/s);
      assert.equal(ui.context.pending.text,'next');
      assert.match(ui.context.messages[0].videoEvidence,/observed saved evidence/);
    }
  }
});

test('invalid segment windows and raw timestamps cannot reach inference or checkpoint',async()=>{
  const plan=V.plan({source:{duration_s:2}},{max_frames:8,sampling_fps:2});
  for(const corrupt of [
    a=>{a.manifest.sampling={};},a=>{a.manifest.sampling.start_s=null;},
    a=>{a.manifest.sampling.end_s='2';},a=>{a.manifest.source.time_origin_s=null;},
    a=>{a.part.frames[0].source_timestamp_s=null;},
    a=>{a.part=null;a.empty_segment=true;a.manifest.frames=[];a.manifest.coverage.sample_count=0;a.manifest.sampling.start_s=null;}
  ]){
    const first=sample(plan.segments[0],2);
    first.manifest.source.time_origin_s=0;
    first.part.frames.forEach(f=>{f.source_timestamp_s-=5;});
    corrupt(first);
    await assert.rejects(V.run({plan,first,observe:assert.fail,checkpoint:assert.fail}),/时间戳无效|分段计划不一致/);
  }
});

test('resume checks the adjacent continuity frame against the last saved timestamp',async()=>{
  const plan=V.plan({source:{duration_s:2}},{sampling_fps:2,max_frames:2});
  await assert.rejects(V.run({plan,continuity:true,observe:assert.fail,checkpoint:assert.fail,
    resume:{notes:[{start_s:0,end_s:1,frames:2,text:'first'}],times:[0,.5]},
    sample:async s=>{const a=sample(s,2);if(!s.index)a.part.frames.at(-1).source_timestamp_s=5.25;return a;}
  }),/衔接帧/);
});

test('checking DeepSeek in between cannot copy native Qwen4 settings to another Qwen model',async()=>{
  const ui=setupPage(),pick=m=>ui.run('applyModelCapabilities('+JSON.stringify(m)+')');
  pick({family:'qwen4-35b-a3b',path:'A',shape_engine:true,vision_available:true,qwen4_temporal:true,qwen4_saved_mode:'native'});
  assert.equal(ui.nodes['native-video'].checked,true);
  pick({family:'deepseek41',path:'B',deepseek_saved:{}});
  ui.nodes['model-path'].value='C';
  await ui.run('importSelectedModel()');
  assert.equal(ui.calls.find(c=>c.url==='/api/import').body.native_video,false);
});

test('saved continuity restores the UI budget without charging for the previous frame twice',()=>{
  const a=videoPage();
  a.fields['video-continuity'].checked=true;
  a.fields['video-continuity'].onchange();
  const sampling=a.saved.video_sampling;
  assert.equal(sampling.max_frames,7);
  for(const frames of [8,2]){
    const b=videoPage();
    b.context.store.get=(key,value)=>key==='video_sampling'?{...sampling,ui_max_frames:frames}:value;
    b.run('{'+source.slice(source.indexOf('const savedVideoSampling ='),source.indexOf('function markVideoPreset('))+'}');
    assert.equal(b.fields['video-continuity'].checked,frames===8);
    assert.equal(b.run('videoSamplingOptions().max_frames'),frames===8?7:2);
    assert.equal(!!b.fields['video-save-progress'].checked,false);
  }
});

test('resume protects an existing draft but allows direct switching of unedited tasks',async()=>{
  const ui=videoPage();installChat(ui);
  const task=thirdAuditTask('complete');
  const refresh=eleventhAuditTaskPanel(ui,async path=>path.endsWith('/list')?
    {tasks:[{...task,completed:2,phase:'complete'}]}:structuredClone(task));
  await refresh();
  const restore=ui.fields['video-task-list'].children[0].children[1].onclick;
  ui.fields.input.value='unsaved question';
  await restore();assert.equal(ui.fields.input.value,'unsaved question');
  assert.equal(ui.run('attachments.length'),0);
  ui.fields.input.value='';
  await restore();assert.equal(ui.fields.input.value,'分析动作');
  task.config.question='other task';
  await restore();assert.equal(ui.fields.input.value,'other task');
  ui.fields.input.value='draft after restore';
  await restore();assert.equal(ui.fields.input.value,'draft after restore');
});

test('LAN changes cannot submit a stale clear flag; explicit local deletion still works',async()=>{
  for(const mode of ['lan','replace','clear']){
    const ui=setupPage(),n=ui.nodes;
    ui.run("render({...state,network:{scope:'local',api_key_configured:true}})");
    n['clear-network-key'].checked=true;
    if(mode==='lan'){
      ui.run("render({...state,network:{scope:'lan',api_key_configured:true}})");
      assert.equal(n['clear-network-key'].checked,false);
      assert.equal(n['clear-network-key'].disabled,true);
    }
    n['network-key'].value='local-test-placeholder';
    n['network-key'].oninput();
    assert.equal(n['clear-network-key'].checked,false);
    if(mode==='clear'){n['clear-network-key'].checked=true;n['clear-network-key'].onchange();}
    await n['network-form'].onsubmit({preventDefault(){}});
    const body=ui.calls.find(c=>c.url==='/api/network').body;
    assert.equal(body.scope,mode==='lan'?'lan':'local');
    assert.equal(body.clear_api_key,mode==='clear');
    assert.equal(body.api_key,mode==='clear'?'':'local-test-placeholder');
  }
});

test('failed status clears stale API and chat links until the next successful poll',async()=>{
  const ui=setupPage(),n=ui.nodes;
  ui.run("render({...state,api_connection:{model_id:'first',base_url:'http://127.0.0.1:8080/v1',api_key_required:true,lan_base_urls:['http://192.168.1.3:8080/v1']}})");
  const snapshot=JSON.parse(ui.run('JSON.stringify(state)'));
  ui.context.setTimeout=()=>1;ui.context.clearTimeout=()=>{};
  ui.context.fetch=async()=>{throw Error('offline');};
  await ui.run('poll()');ui.run('render(state)');
  assert.equal(n['api-connection'].hidden,true);
  assert.equal(n['copy-lan-base'].disabled,true);
  assert.equal(n['api-models-link'].href,undefined);
  assert.equal(n['top-chat'].href,undefined);
  assert.equal(n['error-detail'].textContent,'offline');
  snapshot.api_connection.model_id='second';
  ui.context.fetch=async()=>({ok:true,json:async()=>snapshot});
  await ui.run('poll()');
  assert.equal(n['error-box'].hidden,true);
  assert.equal(n['api-model-id'].value,'second');
  assert.equal(n['copy-lan-base'].disabled,false);
  assert.equal(n['api-models-link'].href,'http://127.0.0.1:8080/v1/models');
});

test('switching DeepSeek folders scopes speed, context and vision and keeps same-folder edits',async()=>{
  const ui=setupPage(),n=ui.nodes;
  const model=(path,deepseek_saved)=>({path,api_model_id:'DS',family:'deepseek41',vision_available:true,dspark_available:true,deepseek_saved});
  const select=(path,prefs)=>ui.run('applyModelCapabilities('+JSON.stringify(model(path,prefs))+')');
  select('A',{context:2048,vision:'gpu',speed:'dspark'});
  assert.deepEqual([n.context.value,n.vision.value,n['deepseek-speed'].value],['2048','gpu','dspark']);
  select('B',{context:4096,vision:'no',speed:'faster'});
  assert.deepEqual([n.context.value,n.vision.value,n['deepseek-speed'].value],['4096','no','faster']);
  select('C',{});
  assert.deepEqual([n.context.value,n.vision.value,n['deepseek-speed'].value],['8192','no','full']);
  n['deepseek-speed'].value='faster';n.vision.value='gpu';n.context.value='1024';
  const prev=ui.context.fetch;
  ui.context.fetch=async(url,opt)=>url==='/api/check'?{ok:true,json:async()=>({model:model('C',{})})}:prev(url,opt);
  n['model-path'].value='C';await ui.run('importSelectedModel()');
  const saved=ui.calls.find(c=>c.url==='/api/import').body;
  assert.deepEqual([saved.context,saved.vision,saved.speed],[1024,'gpu','faster']);
});

test('restoring a video task preserves subtitles before and during the request',async()=>{
  for(const when of ['before','during']){
    const ui=videoPage();installChat(ui);
    const task=thirdAuditTask('complete');let deliver;
    const refresh=eleventhAuditTaskPanel(ui,async path=>path.endsWith('/list')?
      {tasks:[{...task,completed:2,phase:'complete'}]}:new Promise(resolve=>deliver=resolve));
    await refresh();
    const field=ui.fields['video-timed-transcript'];
    if(when==='before')field.value='subtitle draft';
    const pending=ui.fields['video-task-list'].children[0].children[1].onclick();
    if(when==='during')field.value='subtitle draft';
    if(deliver)deliver(task);
    await pending;
    assert.equal(!!deliver,when==='during');
    assert.equal(field.value,'subtitle draft');
    assert.equal(ui.run('attachments.length'),0);
    assert.ok(ui.notices.some(n=>n[0]==='warn'));
  }
});

test('changing video mode after rewind leaves the original chat protocol untouched',()=>{
  const H=require('../serve/web/history.js');
  const original={kind:'video',name:'test.mp4',selected_mode:'frames',part:{type:'strata_video',mode:'frames',frames:[]}};
  const attachments=H.rewind([{role:'user',videos:[original]}],0).draft.videos;
  const select={value:'native',addEventListener:(type,run)=>{assert.equal(type,'change');run();}};
  vm.runInNewContext(source.slice(source.indexOf("$('video-mode').addEventListener"),source.indexOf('function addFiles(')),
    {attachments,$:()=>select});
  assert.equal(attachments[0].part.mode,'native');
  assert.equal(original.part.mode,'frames');
  assert.equal(attachments[0].part.frames,original.part.frames);
});

test('clipboard fallback reports actual success and always removes the temporary text',async()=>{
  for(const result of [false,'throw',true]){
    let count=0,notice,icon;
    const ctx={navigator:{},SPRITE:'sprite',setTimeout(){},tr:(_k,text)=>text,t8Text:zh=>zh,toast:kind=>notice=kind,
      document:{createElement:()=>({select(){},remove(){count--;}}),body:{appendChild(){count++;}},
        execCommand(){if(result==='throw')throw Error('blocked');return result;}}};
    vm.runInNewContext(source.slice(source.indexOf('async function copyText('),source.indexOf('function setTheme(')),ctx);
    await ctx.copyText('example',{querySelector:()=>({setAttribute:(_k,v)=>icon=v})});
    assert.equal(notice,result===true?'success':'warn');
    assert.equal(icon,result===true?'sprite#i-check':undefined);
    assert.equal(count,0);
  }
});

test('first Qwen4 selection restores saved sidecars without overriding CLI switches',async()=>{
  for(const [key,defaults,mtp,loop] of [['mtp',{},'on','off'],['loop',{},'off','on'],
    ['mtp',{qwen4_mtp:'off'},'off','off'],['mtp',{qwen4_loop:'on'},'off','on']]){
    const ui=setupPage(),prev=ui.context.fetch;
    ui.context.overrides=defaults;
    ui.run("initialized=false;selectedFamily=null;previousModelId=null;render({...state,configured:false,running:false,model:null,defaults:{...state.defaults,path:'',vision:'no',native_video:false,...overrides},job:{state:'idle'}})");
    const model={family:'qwen4-35b-a3b',path:'C',api_model_id:'ud',shape_engine:true,qwen4_sidecars:true,
      ['qwen4_saved_'+key]:true,vision_available:false,qwen4_saved_context:8192};
    ui.context.fetch=async(url,opt)=>url==='/api/check'?{ok:true,json:async()=>({model})}:prev(url,opt);
    ui.nodes['model-path'].value='C';await ui.run('check()');await ui.run('importSelectedModel()');
    const saved=ui.calls.find(c=>c.url==='/api/import').body;
    assert.equal(saved.qwen4_mtp,mtp);assert.equal(saved.qwen4_loop,loop);
    assert.equal(saved.context,8192);
  }
});

test('eleventh audit editing the composer during restore preserves the new draft',async()=>{
  const ui=videoPage();installChat(ui);
  const task=thirdAuditTask('complete');let deliver;
  const refresh=eleventhAuditTaskPanel(ui,async path=>path.endsWith('/list')?
    {tasks:[{...task,completed:2,phase:'complete'}]}:new Promise(resolve=>deliver=resolve));
  await refresh();
  const restoring=ui.fields['video-task-list'].children[0].children[1].onclick();
  ui.fields.input.value='新的草稿，不能被覆盖';
  deliver(task);await restoring;
  assert.equal(ui.fields.input.value,'新的草稿，不能被覆盖');
  assert.equal(ui.run('attachments.length'),0);
});

test('eleventh audit existing text attachments do not silently follow a saved analysis',async()=>{
  const ui=videoPage();installChat(ui);
  const task=thirdAuditTask('complete');
  ui.run("attachments.push({kind:'file',name:'private draft.txt',text:'not part of the original question'})");
  let lookups=0;
  const refresh=eleventhAuditTaskPanel(ui,async path=>{
    if(path.endsWith('/list'))return {tasks:[{...task,completed:2,phase:'complete'}]};
    lookups++;return task;
  });
  await refresh();await ui.fields['video-task-list'].children[0].children[1].onclick();
  assert.equal(lookups,0);
  assert.equal(ui.run('attachments.length'),1);
  assert.equal(ui.run('attachments[0].name'),'private draft.txt');
  assert.ok(ui.notices.some(n=>n[0]==='warn'));
});

test('eleventh audit switching saved clips updates or hides the subtitle export',async()=>{
  const ui=videoPage();installChat(ui);
  const saved=thirdAuditTask('complete'), visual=thirdAuditTask('complete');
  const speech={contract_version:1,timeline:'selected_window',status:'complete',cues:[{id:'saved-cue',start_s:.5,end_s:1,text:'第二个视频的对白'}]};
  saved.config.plan=V.plan({source:{duration_s:10}},{sampling_fps:2,max_frames:8,start_s:5,end_s:9});
  saved.state.notes=[{start_s:5,end_s:9,frames:1,text:'saved visual'}];saved.state.times=[5];saved.state.speech=speech;
  saved.config.asr=true;visual.id='visual-only';
  ui.run("lastVideoSpeech={cues:[{text:'第一个视频的对白'}]};$('video-speech-srt').value='第一个视频的对白';$('video-speech-preview').hidden=false");
  const refresh=eleventhAuditTaskPanel(ui,async (path,body)=>path.endsWith('/list')?
    {tasks:[saved,visual].map(t=>({...t,completed:t.state.notes.length,phase:'complete'}))}:structuredClone(body.id===saved.id?saved:visual));
  await refresh();const rows=ui.fields['video-task-list'].children;
  await rows[0].children[1].onclick();
  assert.match(ui.fields['video-speech-srt'].value,/00:00:05,500 --> 00:00:06,000/);
  assert.match(ui.fields['video-speech-srt'].value,/第二个视频的对白/);
  assert.doesNotMatch(ui.fields['video-speech-srt'].value,/第一个视频的对白/);
  assert.equal(ui.fields['video-speech-preview'].hidden,false);
  await rows[1].children[1].onclick();
  assert.equal(ui.fields['video-speech-srt'].value,'');
  assert.equal(ui.fields['video-speech-preview'].hidden,true);
  assert.equal(ui.run('lastVideoSpeech'),null);
});

test('eleventh audit setup distinguishes an unavailable backup without claiming version mismatch',async()=>{
  const ui=setupPage();
  ui.context.fetch=async url=>{
    assert.equal(url,'/api/update/backups');
    return {ok:true,json:async()=>({backups:[
      {id:'missing-backup',from_version:'0.2.25-t8.1',to_version:'0.2.26-t8.1',available:false},
      {id:'present-backup',from_version:'0.2.24-t8.1',to_version:'0.2.26-t8.1',available:true}
    ]})};
  };
  await ui.nodes['backup-list'].onclick();
  const [blocked,valid]=ui.nodes['backup-versions'].children.map(row=>row.children[1]);
  assert.equal(blocked.disabled,true);
  assert.equal(blocked.textContent,'当前不可回退');
  assert.equal(valid.disabled,false);
  assert.equal(valid.textContent,'回退到此版本');
});

test('thirteenth audit failed resampling preserves the old attachment and edited subtitle preview',async()=>{
  const ui=videoPage();
  await ui.run("addVideo({name:'original.mp4',size:100})");
  const old=ui.context.attachments[0];
  ui.context.speechFixture={contract_version:1,timeline:'input',status:'complete',
    cues:[{id:'u1',start_s:1,end_s:2,text:'原字幕'}]};
  ui.run("showVideoSpeech(speechFixture); $('video-speech-srt').value='我正在校对的字幕'; $('video-asr-status').textContent='正在校对'");
  const original=ui.context.fetch;
  ui.context.fetch=async (url, options)=>url==='v1/video/sample' ?
    {ok:false,json:async()=>({error:{message:'decode failed'}})} : original(url,options);
  await ui.run('addVideo(attachments[0].file,attachments[0])');
  assert.equal(ui.context.attachments[0],old);
  assert.equal(ui.fields['video-speech-srt'].value,'我正在校对的字幕');
  assert.equal(ui.fields['video-speech-preview'].hidden,false);
  assert.equal(ui.fields['video-asr-status'].textContent,'正在校对');
});

test('thirteenth audit a successful video replacement retires the previous subtitle preview',async()=>{
  const ui=videoPage();
  await ui.run("addVideo({name:'original.mp4',size:100})");
  ui.context.speechFixture={contract_version:1,timeline:'input',status:'complete',
    cues:[{id:'u1',start_s:1,end_s:2,text:'原字幕'}]};
  ui.run("showVideoSpeech(speechFixture); $('video-speech-srt').value='我正在校对的字幕'");
  await ui.run("addVideo({name:'replacement.mp4',size:100},attachments[0])");
  assert.equal(ui.context.attachments[0].name,'replacement.mp4');
  assert.equal(ui.fields['video-speech-srt'].value,'');
  assert.equal(ui.fields['video-speech-preview'].hidden,true);
  assert.equal(ui.run('lastVideoSpeech'),null);
});

async function thirteenthASR(result) {
  const ui=videoPage(), original=ui.context.fetch;
  ui.context.fetch=async (url,options)=>url==='v1/video/transcribe' ?
    {ok:true,json:async()=>({contract_version:1,timeline:'selected_window',cues:[],...result})} : original(url,options);
  await ui.run("prepareVideoSpeech({encoded:'fixture',plan:{start_s:0,end_s:2}},new AbortController().signal,()=>{})");
  return ui.fields['video-asr-status'].textContent;
}
test('thirteenth audit audio gaps are not called digital silence',async()=>{
  assert.match(await thirteenthASR({status:'silence',audio:{audio_covered_samples:0,gap_samples:32000}}),
    /所选范围没有音轨样本/);
});

test('thirteenth audit real covered digital silence keeps its label',async()=>{
  assert.match(await thirteenthASR({status:'silence',audio:{audio_covered_samples:32000,gap_samples:0}}),
    /所选范围为数字静音/);
});

test('thirteenth audit transcribed time corrections and generic review warning are visible',async()=>{
  const cues=[{id:'u1',start_s:0,end_s:1,text:'开始'}];
  assert.match(await thirteenthASR({status:'complete',cues,requires_review:true,time_correction:{clipped_cues:1,dropped_cues:2}}),
    /已裁剪 1 条、丢弃 2 条，请复核/);
  assert.match(await thirteenthASR({status:'complete',cues,requires_review:true}),/请复核对白及其时间/);
});

test('thirteenth audit restoring a saved transcript keeps the existing review warning',async()=>{
  const ui=videoPage();installChat(ui);
  const saved=thirdAuditTask('complete');
  saved.config.asr=true;
  saved.state.speech={contract_version:1,timeline:'selected_window',status:'complete',requires_review:true,
    time_correction:{clipped_cues:1,dropped_cues:0},cues:[{id:'u1',start_s:.5,end_s:1,text:'已保存的对白'}]};
  const refresh=eleventhAuditTaskPanel(ui,async url=>url.endsWith('/list')?
    {tasks:[{...saved,completed:saved.state.notes.length,phase:'complete'}]}:structuredClone(saved));
  await refresh();
  await ui.fields['video-task-list'].children[0].children[1].onclick();
  assert.match(ui.fields['video-speech-srt'].value,/已保存的对白/);
  assert.match(ui.fields['video-asr-status'].textContent,/使用已保存的时标对白.*已裁剪 1 条、丢弃 0 条，请复核/);
});

function fourteenthBackupList() {
  const ui=setupPage(), pending=[];
  const backup=(from)=>({id:from,from_version:from,to_version:'current',available:true});
  ui.context.fetch=async (url)=>{
    assert.equal(url,'/api/update/backups');
    return new Promise(resolve=>pending.push(resolve));
  };
  const reply=(index,backups)=>pending[index]({ok:true,json:async()=>({backups})});
  const reject=(index,error)=>pending[index]({ok:false,json:async()=>({error})});
  const rows=()=>ui.nodes['backup-versions'].children.map(row=>row.children[0].textContent);
  return {ui,backup,reply,reject,rows,fetch:()=>ui.nodes['backup-list'].onclick()};
}

test('fourteenth audit late older backup list never appends rows to the latest result',async()=>{
  const p=fourteenthBackupList(), older=p.fetch(), newer=p.fetch();
  p.reply(1,[p.backup('latest')]);await newer;
  p.reply(0,[p.backup('stale')]);await older;
  assert.deepEqual(p.rows(),['current → latest ']);
});

test('fourteenth audit obsolete backup request failure cannot cover a newer successful list',async()=>{
  const p=fourteenthBackupList(), older=p.fetch(), newer=p.fetch();
  p.reply(1,[p.backup('latest')]);await newer;
  p.reject(0,'late offline read');await older;
  assert.deepEqual(p.rows(),['current → latest ']);
  assert.equal(p.ui.nodes['error-box'].hidden,true);
});

test('fourteenth audit a restore list started before update cannot insert enabled controls during it',async()=>{
  const p=fourteenthBackupList(), old=p.fetch();
  p.ui.run("render({...state,job:{state:'updating',message:'working'}})");
  p.reply(0,[p.backup('stale')]);await old;
  assert.deepEqual(p.rows(),[]);
  assert.equal(p.ui.nodes['backup-list'].disabled,true);
  p.ui.run("render({...state,job:{state:'error',message:'failed'}})");
  const next=p.fetch();p.reply(1,[p.backup('fresh')]);await next;
  assert.deepEqual(p.rows(),['current → fresh ']);
  assert.equal(p.ui.nodes['backup-versions'].children[0].children[1].disabled,false);
});

test('fourteenth audit a new empty backup list replaces all old rows',async()=>{
  const p=fourteenthBackupList(), first=p.fetch();
  p.reply(0,[p.backup('previous')]);await first;
  const next=p.fetch();p.reply(1,[]);await next;
  assert.deepEqual(p.rows(),[]);
  assert.match(p.ui.nodes['backup-versions'].textContent,/尚无成功升级后的备份/);
});

function sixteenthSetupRequests() {
  const ui=setupPage(), requests=[];
  ui.run("$('shape-info'); $('shape-archive');");
  ui.context.fetch=async (url,options)=>new Promise(resolve=>requests.push({
    url, body:options.body ? JSON.parse(options.body) : null, resolve
  }));
  const reply=(index,value,ok=true)=>requests[index].resolve({ok,json:async()=>value});
  const plan=(name)=>({name,size:1048576,installed_bytes:2097152,sha256:name});
  const speech=(model)=>({settings:{model_dir:model,vad_dir:'saved-vad',quantization:'Q4_K_M',device:'cpu',
    language:'auto',context:'saved context',audio_track:0,channel:'mean',offset_ms:0},capabilities:{supported:true}});
  const inspect=()=>ui.nodes['shape-plan'].onclick();
  const install=()=>ui.nodes['shape-install-go'].onclick();
  const form=()=>ui.nodes['asr-form'].onsubmit({preventDefault(){}});
  const type=(value)=>{ const field=ui.nodes['asr-model-dir'];field.value=value;field.oninput?.(); };
  return {ui,requests,reply,plan,speech,inspect,install,form,type};
}

test('sixteenth audit only the newest engine plan for the same selection is shown',async()=>{
  const p=sixteenthSetupRequests(), old=p.inspect(), latest=p.inspect();
  p.reply(1,p.plan('new engine'));await latest;
  p.reply(0,p.plan('old engine'));await old;
  assert.match(p.ui.nodes['shape-info'].textContent,/new engine/);
  const install=p.install();
  assert.equal(p.requests[2].body.sha256,'new engine');
  p.reply(2,{accepted:true});await install;
});

test('sixteenth audit going away and back does not revive an old engine plan',async()=>{
  const p=sixteenthSetupRequests(), pending=p.inspect();
  const path=p.ui.nodes['model-path'], prior=path.value;
  path.value='other folder';path.oninput();
  path.value=prior;path.oninput();
  p.reply(0,p.plan('expired plan'));await pending;
  assert.equal(p.ui.nodes['shape-install-go'].disabled,true);
  assert.doesNotMatch(p.ui.nodes['shape-info'].textContent,/expired plan/);
});

test('sixteenth audit leaving the newer runtime lane invalidates an in-flight engine plan',async()=>{
  const p=sixteenthSetupRequests(), lane=p.ui.nodes['runtime-lane'];
  lane.value='standard';lane.onchange();
  const pending=p.inspect();
  lane.value='compat';lane.onchange();
  p.reply(0,p.plan('different lane'));await pending;
  assert.equal(p.ui.nodes['shape-install-go'].disabled,true);
  assert.doesNotMatch(p.ui.nodes['shape-info'].textContent,/different lane/);
});

test('sixteenth audit an invalid offline archive may be corrected and submitted with the same verified plan',async()=>{
  const p=sixteenthSetupRequests(), inspect=p.inspect();p.reply(0,p.plan('engine'));await inspect;
  p.ui.nodes['shape-archive'].value='bad archive';
  const bad=p.install();p.reply(1,{error:'invalid archive'},false);await bad;
  assert.equal(p.ui.nodes['shape-install-go'].disabled,false);
  p.ui.nodes['shape-archive'].value='correct archive';
  const fixed=p.install();
  assert.deepEqual(p.requests.map(x=>x.url),['/api/engine/plan','/api/engine/install','/api/engine/install']);
  assert.equal(p.requests[2].body.archive,'correct archive');
  p.reply(2,{accepted:true});await fixed;
  assert.equal(p.ui.nodes['shape-install-go'].disabled,true);
});

test('sixteenth audit engine actions respect a busy launcher and recover afterwards',async()=>{
  const p=sixteenthSetupRequests(), inspect=p.inspect();p.reply(0,p.plan('engine'));await inspect;
  p.ui.run("render({...state,job:{state:'configuring',message:'switching'}})");
  assert.equal(p.ui.nodes['shape-plan'].disabled,true);
  assert.equal(p.ui.nodes['shape-install-go'].disabled,true);
  await p.install();await p.inspect();
  assert.equal(p.requests.length,1);
  p.ui.run("render({...state,job:{state:'ready',message:'ready'}})");
  assert.equal(p.ui.nodes['shape-plan'].disabled,false);
  assert.equal(p.ui.nodes['shape-install-go'].disabled,false);
});

test('sixteenth audit default speech settings populate the form when untouched',async()=>{
  const p=sixteenthSetupRequests(), load=p.ui.run('loadAsrSettings()');
  p.reply(0,p.speech('configured-model'));await load;
  assert.equal(p.ui.nodes['asr-model-dir'].value,'configured-model');
  assert.equal(p.ui.nodes['asr-vad-dir'].value,'saved-vad');
});

test('sixteenth audit a delayed speech settings load preserves typed fields but fills untouched defaults',async()=>{
  const p=sixteenthSetupRequests(), load=p.ui.run('loadAsrSettings()');
  p.type('my new model');
  p.reply(0,p.speech('old model'));await load;
  assert.equal(p.ui.nodes['asr-model-dir'].value,'my new model');
  assert.equal(p.ui.nodes['asr-vad-dir'].value,'saved-vad');
});

test('sixteenth audit a delayed settings GET cannot roll back a completed speech save',async()=>{
  const p=sixteenthSetupRequests(), load=p.ui.run('loadAsrSettings()');
  p.type('new');const save=p.form();
  p.reply(1,p.speech('canonical new model'));await save;
  p.reply(0,p.speech('previous stored model'));await load;
  assert.equal(p.ui.nodes['asr-model-dir'].value,'canonical new model');
});

test('sixteenth audit editing speech settings during save preserves the new unsaved draft',async()=>{
  const p=sixteenthSetupRequests();
  p.type('first model');const save=p.form();
  p.type('second model');
  p.reply(0,p.speech('canonical first model'));await save;
  assert.equal(p.ui.nodes['asr-model-dir'].value,'second model');
  assert.equal(p.ui.nodes['asr-vad-dir'].value,'saved-vad');
  assert.match(p.ui.nodes['asr-settings-status'].textContent,/保存/);
  assert.equal(p.ui.nodes['asr-save'].disabled,false);
});

function seventeenthHistoryUI() {
  const ui=videoPage();installChat(ui);
  const H=require('../serve/web/history.js');
  Object.assign(ui.context,{H,StrataHistory:H,historyReady:()=>true,commit:keep=>{ui.context.messages=keep;}});
  const actions=fs.readFileSync(path.join(__dirname,'../serve/web/chats-ui.js'),'utf8');
  ui.run(actions.slice(actions.indexOf('function regenerateAt('),actions.indexOf('function editAnswerAt(')));
  return ui;
}
const seventeenthTick=String.fromCharCode(96);
function seventeenthText() { return (seventeenthTick+'a').repeat(256*1024); }

test('seventeenth audit a legal 512 KiB attachment with many backtick runs builds its prompt',()=>{
  const ui=seventeenthHistoryUI(),text=seventeenthText(),fence=seventeenthTick.repeat(3);
  ui.context.file={name:'dense.md',text};
  assert.equal(ui.run('fileBlock(file)'),'File: dense.md\n'+fence+'\n'+text+'\n'+fence);
});

test('seventeenth audit sending that large markdown attachment still reaches the model and leaves no busy lock',async()=>{
  const ui=seventeenthHistoryUI();
  ui.context.attachments.push({kind:'file',name:'dense.md',text:seventeenthText()});
  await ui.run('send()');
  assert.equal(ui.calls.length,1);
  assert.match(ui.calls[0].body.messages[0].content,/File: dense\.md/);
  assert.equal(ui.run('busy'),null);
  assert.equal(ui.run('messages[1].text'),'最终视频分析');
});

test('seventeenth audit text file fences remain longer than their longest run',()=>{
  const ui=seventeenthHistoryUI(),fence=seventeenthTick.repeat(9),text='start '+seventeenthTick.repeat(8)+' mid '+seventeenthTick;
  ui.context.file={name:'short.md',text};
  assert.equal(ui.run('fileBlock(file)'),'File: short.md\n'+fence+'\n'+text+'\n'+fence);
});

async function seventeenthStoredVideo(withSpeech=false) {
  const ui=seventeenthHistoryUI();
  ui.fields['video-processing'].value='segmented';
  ui.fields['video-fps'].value=2;
  await ui.run("addVideo({name:'old clip.mp4',size:100})");
  if(withSpeech)ui.fields['video-timed-transcript'].value='原始对白字幕';
  await ui.run('send()');
  assert.equal(ui.run('messages[0].videos[0].analysis.coverage.analysis_completed'),true);
  ui.context.messages=ui.context.H.cleanMessages(ui.context.messages);
  ui.calls.length=0;
  return ui;
}

test('seventeenth audit finished video reopens after reload without original file but rewind still reports it missing',async()=>{
  const ui=await seventeenthStoredVideo();
  assert.equal(ui.run('H.draftOf(messages[0]).lost'),1);
  assert.equal(ui.run('messages[0].videos[0].part'),undefined);
  assert.equal(ui.run('messages[0].videos[0].file'),undefined);
  await ui.run('regenerateAt(1)');
  assert.equal(ui.calls.length,1);
  assert.equal(ui.calls[0].body.stream,true);
  assert.match(ui.calls[0].body.messages[0].content,/视频分段证据/);
  assert.equal(ui.run('messages[1].text'),'最终视频分析');
});

test('seventeenth audit incomplete or mismatched video evidence and missing images cannot bypass the attachment guard',async()=>{
  for(const patch of [
    "messages[0].videos[0].analysis.coverage.analysis_completed=false",
    "messages[0].videos[0].analysis.coverage.window_end_s-=.25",
    "messages[0].images=[{name:'missing.png'}]"
  ]) {
    const ui=await seventeenthStoredVideo();
    ui.run(patch);
    assert.equal(ui.run('regenerateAt(1)'),false);
    assert.equal(ui.calls.length,0);
  }
});

test('seventeenth audit regenerated saved video uses its finished evidence without another sampling or inference pass',async()=>{
  const ui=await seventeenthStoredVideo();
  const original=ui.run('messages[0].videos[0].analysis.evidence');
  ui.run('messages.pop()');
  await ui.run('generateReply()');
  assert.equal(ui.calls.length,1);
  assert.equal(ui.calls[0].body.stream,true);
  assert.match(ui.calls[0].body.messages[0].content,/视频分段证据/);
  assert.equal(ui.run('messages[0].videos[0].analysis.evidence'),original);
});

test('seventeenth audit regenerated audio-visual video keeps its own evidence and ignores a new draft subtitle',async()=>{
  const ui=await seventeenthStoredVideo(true);
  ui.fields['video-timed-transcript'].value='不属于旧视频的新对白';
  await ui.run('regenerateAt(1)');
  assert.equal(ui.calls.length,1);
  assert.match(ui.calls[0].body.messages[0].content,/音画分段证据/);
  assert.doesNotMatch(ui.calls[0].body.messages[0].content,/不属于旧视频/);
  assert.match(ui.calls[0].body.messages.at(-1).content,/引用对白ID/);
  assert.equal(ui.fields['video-timed-transcript'].value,'不属于旧视频的新对白');
});

test('seventeenth audit same-page single video regeneration keeps its original speech evidence with ASR now off',async()=>{
  const ui=seventeenthHistoryUI();
  await ui.run("addVideo({name:'single.mp4',size:100})");
  ui.fields['video-timed-transcript'].value='保存前字幕';
  await ui.run('send()');
  const evidence=ui.run('messages[0].speechEvidence');
  assert.match(evidence,/向右移动/);
  ui.fields['video-timed-transcript'].value='';ui.calls.length=0;
  await ui.run('regenerateAt(1)');
  assert.equal(ui.calls.length,1);
  assert.equal(ui.run('messages[0].speechEvidence'),evidence);
  assert.match(ui.calls[0].body.messages[0].content[0].text,/向右移动/);
});

test('seventeenth audit visual-only single video regeneration never sends a pending draft subtitle to the parser',async()=>{
  const ui=seventeenthHistoryUI();
  await ui.run("addVideo({name:'visual-only.mp4',size:100})");
  await ui.run('send()');
  ui.fields['video-timed-transcript'].value='这是下一条消息的草稿';
  ui.calls.length=0;
  await ui.run('regenerateAt(1)');
  assert.deepEqual(ui.calls.map(c=>c.url),['v1/chat/completions']);
  assert.equal(ui.run('messages[0].speechEvidence'),undefined);
  assert.equal(ui.fields['video-timed-transcript'].value,'这是下一条消息的草稿');
});

test('interaction audit manual subtitles are used once, not sent with the next video',async()=>{
  const ui=videoPage();installChat(ui);
  await ui.run("addVideo({name:'first.mp4',size:100})");
  ui.fields['video-timed-transcript'].value='subtitle for first only';
  await ui.run('send()');
  assert.equal(ui.fields['video-timed-transcript'].value,'');
  assert.match(ui.fields['video-speech-srt'].value,/向右移动/);
  await ui.run("addVideo({name:'second.mp4',size:100})");
  ui.fields.input.value='Next video';
  await ui.run('send()');
  assert.equal(ui.calls.filter(c=>c.url==='v1/asr/transcript/parse').length,1);
  assert.equal(ui.run('messages[2].speechEvidence'),undefined);
});

test('interaction audit a rejected manual subtitle remains available for correction',async()=>{
  const ui=videoPage(),orig=ui.context.fetch;
  ui.context.fetch=(url,opts)=>url==='v1/asr/transcript/parse' ?
    Promise.resolve({ok:false,json:async()=>({error:{message:'subtitle timestamp cannot be read'}})}) : orig(url,opts);
  ui.fields['video-timed-transcript'].value='my draft to fix';
  await assert.rejects(ui.run("prepareVideoSpeech({plan:{start_s:0,end_s:2}},new AbortController().signal,()=>{})"),/timestamp/);
  assert.equal(ui.fields['video-timed-transcript'].value,'my draft to fix');
});

test('interaction audit a late successful parser never clears a newer subtitle draft',async()=>{
  const ui=videoPage(),orig=ui.context.fetch;
  ui.fields['video-timed-transcript'].value='the submitted subtitle';
  ui.context.fetch=(url,opts)=>{
    const request=orig(url,opts);
    ui.fields['video-timed-transcript'].value='the new draft';
    return request;
  };
  await ui.run("prepareVideoSpeech({plan:{start_s:0,end_s:2}},new AbortController().signal,()=>{})");
  assert.equal(ui.fields['video-timed-transcript'].value,'the new draft');
});

test('model recheck never leaves a different folder marked as verified',async()=>{
  const ui=setupPage();
  await ui.run('scan()');
  ui.nodes['model-path'].value='E:\\new';
  await ui.run('check()');
  assert.equal(ui.nodes['check-result'].hidden,false);
  await ui.nodes.candidates.children[0].querySelector('.candidate-select').onclick();
  assert.equal(ui.nodes['check-result'].hidden,true);
  assert.equal(ui.nodes['checked-api-model'].hidden,true);
});

test('a past prepared folder cannot displace the live model after reload',()=>{
  const ui=setupPage();
  ui.run("render({...state,prepared_model:{path:'stale',family:'qwen'}})");
  assert.equal(ui.nodes['model-path'].value,'E:\\old');
  ui.run("render({...state,running:false,job:{state:'prepared'},prepared_model:{path:'new',family:'qwen'}})");
  assert.equal(ui.nodes['model-path'].value,'new');
});

test('retry after an earlier job error enters only the newly started chat',async()=>{
  const ui=setupPage();
  ui.run("render({...state,job:{state:'error',message:'failed',error:'previous failure'}})");
  ui.nodes['model-path'].value='E:\\new';
  await ui.run('importSelectedModel()');
  assert.equal(ui.navigations.length,0);
  assert.equal(ui.nodes['error-box'].hidden,true);
  ui.run("render({...state,job:{state:'ready',message:'ready'}})");
  assert.deepEqual(ui.navigations,['http://127.0.0.1:8080/']);
});

test('failed to load a saved configuration is visible without launching anything',()=>{
  const ui=setupPage();
  ui.run("initialized=false;render({...state,running:false,configured:false,model:null,job:{state:'idle'},configuration_error:'model moved'})");
  assert.match(ui.nodes['error-detail']?.textContent || '',/model moved/);
  assert.equal(ui.nodes['error-box'].hidden,false);
  assert.equal(ui.calls.length,0);
});

test('a saved DeepSeek tower is not downgraded on first paint or on save',async()=>{
  const ui=setupPage(false,false,'deepseek41');
  ui.run("initialized=false; selectedFamily=null; render({...state, model:{family:'deepseek41',vision_available:true,path:'D:/DS'},defaults:{...state.defaults,path:'D:/DS',vision:'gpu'}})");
  assert.equal(ui.nodes.vision.value,'gpu');
  const prior=ui.context.fetch;
  ui.context.fetch=async(url,opt)=>url==='/api/check'?{ok:true,json:async()=>({model:{family:'deepseek41',vision_available:true,path:'D:/DS'}})}:prior(url,opt);
  await ui.run('importSelectedModel()');
  assert.equal(ui.calls.find(c=>c.url==='/api/import').body.vision,'gpu');
  ui.run("applyModelCapabilities({family:'deepseek41',vision_available:false})");
  assert.equal(ui.nodes.vision.value,'no');
});

test('HIP and text-only choices cannot submit native video without a reader',()=>{
  const ui=setupPage();
  ui.nodes.backend.value='hip';ui.nodes.backend.onchange();
  ui.run('render(state)');
  assert.equal(ui.nodes['native-video'].disabled,true);
  assert.equal(ui.nodes['native-video'].checked,false);
  ui.nodes.backend.value='cuda';ui.nodes.backend.onchange();
  ui.nodes.vision.value='no';ui.nodes.vision.onchange();
  if(!ui.nodes['native-video'].disabled){
    ui.nodes['native-video'].checked=true;ui.nodes['native-video'].onchange();
    assert.notEqual(ui.nodes.vision.value,'no');
  }
  ui.nodes.vision.value='cpu';ui.nodes.vision.onchange();
  assert.equal(ui.nodes['native-video'].disabled,false);
  ui.run("applyModelCapabilities({family:'qwen36'})");
  assert.equal(ui.nodes['native-video'].disabled,true);
});

test('engine choices and extension checkboxes freeze during a job and unlock afterwards',()=>{
  const ui=setupPage();
  for(const state of ['configuring','starting','updating','ready']){
    ui.run("render({...state,job:{state:'"+state+"'}})");
    for(const id of ['q4-mtp','q4-loop','runtime-lane','shape-archive'])
      assert.equal(ui.nodes[id].disabled,state!=='ready',id);
  }
});

test('API save status tracks completion and recovery instead of showing indefinite progress',async()=>{
  for(const error of [null,'old service restored']){
    const ui=setupPage();
    await ui.nodes['network-form'].onsubmit({preventDefault(){}});
    ui.run("render({...state,job:{state:'starting'}})");
    assert.match(ui.nodes['network-save-status'].textContent,/正在/);
    ui.run("render({...state,job:{state:'ready',message:'done',error:"+JSON.stringify(error)+"}})");
    assert.match(ui.nodes['network-save-status'].textContent,error?/未应用|失败/:/已保存/);
  }
});

test('late status and repeated click cannot interrupt an API save',async()=>{
  const ui=setupPage(), queue=[];
  ui.context.setTimeout=()=>1;ui.context.clearTimeout=()=>{};
  ui.context.fetch=async url=>new Promise(resolve=>queue.push({url,resolve}));
  const poll=ui.run('poll()');
  const submit=()=>ui.nodes['network-form'].onsubmit({preventDefault(){}});
  const save=submit();submit();
  assert.deepEqual(queue.map(v=>v.url),['/api/status','/api/network']);
  queue[1].resolve({ok:true,json:async()=>({accepted:true})});await save;
  const older=ui.run("({...state,job:{state:'ready',message:'previous'}})");
  queue[0].resolve({ok:true,json:async()=>older});await poll;
  assert.equal(ui.nodes['save-network'].disabled,true);
});

test('source frames do not claim a preset rate and user presets exit source mode',()=>{
  for(const choice of ['8','32','64','dense24','dense30','single']){
    const {fields:f,run}=videoPage();
    f['video-mode'].value='frames';f['video-duration'].value='12';
    f['video-preset'].value='dense24';f['video-preset'].onchange();
    f['video-strategy'].value='source';f['video-strategy'].onchange();
    assert.equal(f['video-preset'].value,'custom');
    assert.doesNotMatch(f['video-sampling-status'].textContent,/288/);
    const field=f[choice==='single'?'video-processing':'video-preset'];
    field.value=choice;field.onchange();
    const options=run('videoSamplingOptions()');
    assert.equal(options.sampling_strategy,undefined);
    assert.equal(f['video-fps'].disabled,false);
    assert.equal(!!options.segmented,choice.startsWith('dense'));
    if(/^\d+$/.test(choice))assert.equal(options.max_frames,Number(choice));
  }
});

test('single-pass estimates respect preset and native segment caps',()=>{
  const {fields:f,run}=videoPage();
  f['video-duration'].value='12';
  f['video-preset'].value='64';f['video-preset'].onchange();
  assert.doesNotMatch(f['video-sampling-status'].textContent,/48 帧/);
  assert.match(f['video-sampling-status'].textContent,/16 帧/);
  f['video-mode'].value='frames';
  f['video-preset'].value='8';f['video-preset'].onchange();
  assert.match(f['video-sampling-status'].textContent,/8 帧/);
  assert.doesNotMatch(f['video-sampling-status'].textContent,/12 帧/);
  f['video-preset'].value='dense24';f['video-preset'].onchange();
  assert.match(f['video-sampling-status'].textContent,/288 帧/);
  assert.equal(run('videoSamplingOptions().segmented'),true);
});

test('source indexing cannot be blocked by a disabled invalid manual rate',()=>{
  for (const stale of ['', '0', '125']) {
    const {fields:f,run}=videoPage();
    f['video-fps'].value=stale;
    f['video-strategy'].value='source';
    f['video-strategy'].onchange();
    assert.equal(f['video-fps'].disabled,true);
    assert.equal(run('videoSamplingOptions().sampling_strategy'),'source');
  }
});

test('checking continuity enables segments; one-shot mode clears it',()=>{
  const {fields:f,run}=videoPage();
  f['video-continuity'].checked=true;
  f['video-continuity'].onchange?.();
  assert.equal(run('videoSamplingOptions().continuity'),true);
  assert.equal(f['video-processing'].value,'segmented');
  f['video-processing'].value='single';f['video-processing'].onchange();
  assert.equal(f['video-continuity'].checked,false);
  f['video-continuity'].checked=true;f['video-continuity'].onchange();
  f['video-preset'].value='32';f['video-preset'].onchange();
  assert.equal(f['video-continuity'].checked,false);
});

test('an older directory list does not replace a newer manual scan',async()=>{
  const ui=setupPage(), requests=[];
  ui.context.fetch=()=>new Promise(resolve=>requests.push(resolve));
  const first=ui.run('scan()'),now=ui.run('scan()');
  const list=label=>({ok:true,json:async()=>({models:[{path:label,label}]})});
  requests[1](list('new')); await now;
  requests[0](list('old')); await first;
  assert.equal(ui.nodes.candidates.children[0].dataset.path,'new');
});

test('repeated sampling leaves the latest inline coverage, not a stack of blocking notices',async()=>{
  const ui=videoPage();
  await ui.run("addVideo({name:'clip.mp4',size:100})");
  await ui.run('addVideo(attachments[0].file,attachments[0])');
  assert.equal(ui.run('attachments.length'),1);
  assert.equal(ui.notices.length,0);
  ui.run('updateVideoSampling()');
  assert.match(ui.fields['video-sampling-status'].textContent,/分析范围/);
});

test('T8 sticky chat entry keeps a running model on failed import and clears stale links',()=>{
  const ui=setupPage();
  assert.equal(ui.nodes['top-chat'].href,'http://127.0.0.1:8080/');
  ui.run("render({...state,job:{state:'ready',message:'restored',error:'Traceback (most recent call last): Not enough space to prepare the Qwen4 GGUF'}})");
  assert.match(ui.nodes['error-detail'].textContent,/空间不足/);
  assert.equal(ui.nodes['error-trace'].hidden,false);
  assert.equal(ui.nodes['top-chat'].href,ui.nodes['enter-chat'].href);
  ui.run("render({...state,job:{state:'starting'}})");
  assert.equal(ui.nodes['top-chat'].href,undefined);
  ui.run("render({...state,job:{state:'ready'},chat_url:'https://other.invalid/'})");
  assert.equal(ui.nodes['top-chat'].href,undefined);
  ui.run("render({...state,job:{state:'ready'},chat_url:'http://127.0.0.1:8888/',running:false})");
  assert.equal(ui.nodes['top-chat'].href,undefined);
});

test('Qwen4 identical API IDs in different folders do not share opt-ins',()=>{
  const ui=setupPage();
  const pick=(path,settings={})=>ui.run('applyModelCapabilities('+JSON.stringify({
    family:'qwen4-35b-a3b',api_model_id:'same-id',shape_engine:true,path,
    vision_available:true,qwen4_temporal:true,qwen4_sidecars:false,...settings})+')');
  pick('A');
  ui.nodes['mode-native'].onclick();
  pick('A');
  assert.equal(ui.nodes['native-video'].checked,true);
  pick('B');
  assert.equal(ui.nodes['native-video'].checked,false);
  assert.equal(ui.nodes.vision.value,'cpu');
  pick('A',{qwen4_saved_mode:'native'});
  assert.equal(ui.nodes['native-video'].checked,true);
  const draft={api_model_id:'other-id',qwen4_temporal:false,qwen4_sidecars:true};
  for(const key of ['mtp','loop']){
    pick('C',draft);
    ui.nodes['q4-'+key].checked=true;
    pick('C',draft);
    assert.equal(ui.nodes['q4-'+key].checked,true);
    pick('D',draft);
    assert.equal(ui.nodes['q4-'+key].checked,false);
    pick('C',{...draft,['qwen4_saved_'+key]:true});
    assert.equal(ui.nodes['q4-'+key].checked,true);
    pick('D',draft);
  }
});

test('Qwen4 explains a missing SQV1 choice without claiming the bundled projector is compatible',()=>{
  const ui=setupPage();
  for(const available of [false,true]) {
    ui.context.model={family:'qwen4-35b-a3b',shape_engine:true,path:'A',vision_available:available,qwen4_temporal:false};
    ui.run('applyModelCapabilities(model)');
    assert.match(ui.nodes['media-note'].textContent,/OpenUncensored.*AtomicChat.*mmproj.*VisionReady.*不能用于 Qwen4/);
    assert.equal(ui.nodes['native-video'].disabled,true);
    assert.equal(ui.nodes['q4-modes'].hidden,true);
  }
});

test('T8 Qwen4 has explicit modes and never inherits text-only or native from a different model',()=>{
  const ui=setupPage();
  ui.run("applyModelCapabilities({family:'qwen4-35b-a3b',shape_engine:true, path:'A',vision_available:false})");
  assert.equal(ui.nodes.vision.value,'no');
  assert.match(ui.nodes['media-note'].textContent,/mmproj/);
  ui.run("applyModelCapabilities({family:'qwen4-35b-a3b',shape_engine:true,path:'B',vision_available:true,qwen4_temporal:true})");
  assert.equal(ui.nodes.vision.value,'cpu');
  assert.equal(ui.nodes['native-video'].checked,false);
  assert.match(ui.nodes['native-video-hint'].textContent,/sm_86.*RTX 30.*sm_89.*sm_120.*5090/);
  ui.nodes['mode-native'].onclick();
  assert.equal(ui.nodes['native-video'].checked,true);
  ui.run("applyModelCapabilities({family:'qwen4-35b-a3b',shape_engine:true,path:'C',vision_available:true,qwen4_temporal:true})");
  assert.equal(ui.nodes['native-video'].checked,false);
  ui.run("applyModelCapabilities({family:'qwen4-35b-a3b',shape_engine:true,path:'B',vision_available:true,qwen4_temporal:true,qwen4_saved_mode:'native'})");
  assert.equal(ui.nodes['native-video'].checked,true);
  ui.nodes['mode-text'].onclick();
  assert.equal(ui.nodes.vision.value,'no');
  assert.equal(ui.nodes['native-video'].checked,false);
  assert.match(ui.nodes['media-note'].textContent,/仅文本不能/);
  ui.nodes['mode-frames'].onclick();
  assert.equal(ui.nodes.vision.value,'cpu');
});

test('T8 video answer clipped while thinking shows a useful error instead of a blank bubble',async()=>{
  const ui=videoPage();installChat(ui);
  ui.context.settings.thinking='high';
  ui.context.messages=[{role:'user',text:'test',videoEvidence:'sample'}];
  let payload;
  ui.context.fetch=async (url,options)=>{
    payload=JSON.parse(options.body);
    let done=false;
    return {ok:true,body:{getReader:()=>({read:async()=>{
      if(done)return {done:true};done=true;
      return {done:false,value:new TextEncoder().encode('data: '+JSON.stringify({choices:[{delta:{reasoning_content:'partial'},finish_reason:'length'}]})+'\n\ndata: [DONE]\n\n')};
    }})}};
  };
  await ui.run('generateReply()');
  assert.equal(payload.reasoning_budget_tokens,2048);
  assert.match(ui.context.messages.at(-1).error,/上下文/);
  assert.equal(ui.context.busy,null);
});

function fitPage(active=true) {
  const ui=videoPage();installChat(ui);
  ui.context.health={model:'ds',family:'deepseek41',max_context:8192,strata_compact_history:active};
  ui.context.messages=[{role:'user',text:'旧问题'},{role:'assistant',text:'旧答案'},{role:'user',text:'最新问题'}];
  return ui;
}

test('1214 Auto-fit is opt-in, saved separately, and hidden on unsupported servers',()=>{
  const ui=fitPage();
  ui.context.Option=function(label,value){this.value=value;};
  ui.context.setupLink='';
  ui.run(source.slice(source.indexOf('function historyFitHelp()'),source.indexOf("$('quick-context').onchange")));
  ui.run('contextChoices()');
  assert.equal(ui.fields['history-fit-option'].hidden,false);
  assert.match(ui.fields['history-fit-option'].title,/摘录/);
  assert.equal(ui.fields['history-fit'].checked,false);
  ui.run("$('history-fit').checked=true; $('history-fit').onchange()");
  assert.equal(ui.saved.ds1214_autofit,true);
  ui.run("health={family:'qwen',max_context:32768}; contextChoices()");
  assert.equal(ui.fields['history-fit-option'].hidden,true);
});

test('1214 Auto-fit transmits full history, presents the actual server budget once and keeps the local text',async()=>{
  const ui=fitPage();
  ui.run("$('history-fit').checked=true");
  const seen=[];
  ui.context.fetch=async(url,options)=>{
    seen.push(JSON.parse(options.body));
    const report={original_tokens:9250,prompt_tokens:3341,omitted_turns:3,excerpt_turns:1};
    const lines=[{choices:[{delta:{role:'assistant'}}],strata_context:report},
      {choices:[{delta:{content:'365'},finish_reason:'stop'}],strata_context:report,
       usage:{prompt_tokens:3341,completion_tokens:3}}];
    const packet=lines.map(value=>'data: '+JSON.stringify(value)+'\n\n').join('')+'data: [DONE]\n\n';
    let done=false;
    return {ok:true,body:{getReader:()=>({read:async()=>{
      if(done)return {done:true};done=true;
      return {done:false,value:new TextEncoder().encode(packet)};
    }})}};
  };
  await ui.run('generateReply()');
  assert.equal(seen.length,1);
  assert.equal(seen[0].strata_compact_history,true);
  assert.deepEqual(seen[0].messages.map(m=>m.content),['旧问题','旧答案','最新问题']);
  const m=ui.context.messages.at(-1);
  assert.equal(m.text,'365');
  assert.equal(m.meta.split('本轮压缩').length,2);
  assert.match(m.meta,/9250 → 3341 tokens.*摘录 1 轮，略过 3 轮.*原记录保留/);
  assert.equal(ui.saved.chat[1].text,'旧答案');
  assert.equal(ui.context.busy,null);
});

test('Auto-fit never leaks into image, opt-out or other-model requests',async()=>{
  for(const kind of ['images','disabled','unsupported']) {
    const ui=fitPage(kind!=='unsupported');
    if(kind!=='disabled')ui.run("$('history-fit').checked=true");
    if(kind==='images')ui.context.messages[0].images=[{url:'data:image/png;base64,YQ=='}];
    await ui.run('generateReply()');
    const body=ui.calls.find(c=>c.url==='v1/chat/completions').body;
    assert.equal('strata_compact_history' in body,false);
    if(kind==='images')assert.equal(body.messages[0].content[1].type,'image_url');
  }
});

test('1214 context errors explain when an older turn can help, and do not silently retry',async()=>{
  for(const mode of ['older','single','already']) {
    const ui=fitPage();
    if(mode==='single')ui.context.messages=ui.context.messages.slice(-1);
    if(mode==='already')ui.run("$('history-fit').checked=true");
    let calls=0;
    ui.context.fetch=async()=>{calls++;return {ok:false,status:400,json:async()=>({
      error:{message:'request exceeds the context window: prompt (9250 tokens) leaves no room'}})};};
    await ui.run('generateReply()');
    assert.equal(calls,1);
    assert.match(ui.context.messages.at(-1).error,mode==='older'?/勾选.*自动压缩/:/缩短当前问题/);
    assert.equal(ui.context.messages.at(-2).text,'最新问题');
    assert.equal(ui.context.messages.at(-1).fitRetry,mode==='older');
  }
});

test('1214 retry is one-shot, guards stale actions and does not duplicate the rejected question',async()=>{
  const ui=fitPage(), actions=fs.readFileSync(path.join(__dirname,'../serve/web/chats-ui.js'),'utf8');
  Object.assign(ui.context,{historyLocked:()=>!!ui.context.busy,setMessages:next=>{ui.context.messages=next;}});
  ui.run(actions.slice(actions.indexOf('function canRetryWithFit('),actions.indexOf('function msgActions(')));
  const failed=ui.context.failed={role:'assistant',text:'',error:'context',fitRetry:true};
  ui.context.messages.push(failed);
  ui.context.busy={};
  assert.equal(ui.run('retryWithFit(failed,3)'),false);
  ui.context.busy=null;
  ui.context.messages[2].files=[{name:'missing.txt'}];
  assert.equal(ui.run('retryWithFit(failed,3)'),false);
  delete ui.context.messages[2].files;
  await ui.run('retryWithFit(failed,3)');
  assert.equal(ui.run('retryWithFit(failed,3)'),false);
  assert.equal(ui.calls.length,1);
  assert.equal(ui.calls[0].body.strata_compact_history,true);
  assert.deepEqual(ui.calls[0].body.messages.map(m=>m.content),['旧问题','旧答案','最新问题']);
  assert.equal(ui.context.messages.length,4);
  assert.equal(ui.saved.ds1214_autofit,undefined);
});

test('1214 short remaining budget while thinking explains Auto-fit without replacing reasoning',async()=>{
  const ui=fitPage();
  const packet={usage:{prompt_tokens:8100,completion_tokens:84},choices:[{delta:{reasoning_content:'partial'},finish_reason:'length'}]};
  ui.context.fetch=async()=>({ok:true,body:{getReader:()=>({read:async()=>({
    done:false,value:new TextEncoder().encode('data: '+JSON.stringify(packet)+'\n\ndata: [DONE]\n\n')
  })})}});
  await ui.run('generateReply()');
  const m=ui.context.messages.at(-1);
  assert.equal(m.reasoning,'partial');
  assert.equal(m.fitRetry,undefined);
  assert.match(m.error,/自动压缩/);
});

test('1214 warns before the next turn fills 8K and keeps a clipped reply visible',async()=>{
  for(const reason of ['stop','length']) {
    const ui=fitPage();
    const packet={usage:{prompt_tokens:8100,completion_tokens:84},choices:[{delta:{content:'partial'},finish_reason:reason}]};
    ui.context.fetch=async()=>({ok:true,body:{getReader:()=>({read:async()=>({
      done:false,value:new TextEncoder().encode('data: '+JSON.stringify(packet)+'\n\ndata: [DONE]\n\n')
    })})}});
    await ui.run('generateReply()');
    const m=ui.context.messages.at(-1);
    assert.equal(m.text,'partial');
    assert.match(m.meta,/自动压缩/);
    assert.match(m.meta,reason==='length'?/回答已达长度上限/:/上下文快满/);
  }
});

test('DeepSeek quick selector uses all portable sizes and keeps a custom active value',()=>{
  const select={setAttribute(){},replaceChildren(...opts){this.options=opts;}};
  const ui={health:{family:'deepseek41',max_context:24576},setupLink:'http://127.0.0.1:8182/',
    busy:false,$:()=>select,t8Text:zh=>zh,Option:function(label,value){this.value=value;}};
  const js=source.slice(source.indexOf('function contextChoices()'),source.indexOf("$('quick-context').onchange"));
  vm.runInNewContext(js+';contextChoices()',ui);
  assert.equal(select.value,'24576');
  assert.deepEqual(select.options.map(o=>Number(o.value)),[2048,4096,8192,16384,24576,32768,65536,131072]);
});

test('changing packs does not treat the prior model context as a new DeepSeek edit',()=>{
  const u=setupPage(), n=u.nodes;
  n.context.value='65536'; n.context.oninput();
  n['model-path'].value='D:/DS';
  u.run("applyModelCapabilities({family:'deepseek41',path:'D:/DS'})");
  assert.equal(n.context.value,'8192');
  n['model-path'].value='D:/other';
  n.context.value='32768';n.context.oninput();
  u.run("applyModelCapabilities({family:'deepseek41',path:'D:/other'})");
  assert.equal(n.context.value,'32768');
});

test('DeepSeek recheck keeps edited long context, respects the pack and restores the saved value',async()=>{
  for (const size of [16384,32768,65536,131072]) {
    const u=setupPage(false,false,'deepseek41');
    u.nodes['model-path'].value='D:/DS';
    u.run("applyModelCapabilities({family:'deepseek41',path:'D:/DS',deepseek_saved:{context:16384}})");
    assert.equal(u.nodes.context.value,'16384');
    u.nodes.context.value=String(size);u.nodes.context.oninput();
    await u.run('importSelectedModel()');
    assert.equal(u.calls.find(c=>c.url==='/api/import').body.context,size);
  }
  const u=setupPage();
  u.run("applyModelCapabilities({family:'deepseek41',path:'D:/short',context_limit:4096})");
  assert.equal(u.nodes.context.max,'4096');
  assert.equal(u.nodes.context.value,'4096');
  u.run("applyModelCapabilities({family:'qwen',path:'Q'})");
  assert.equal(u.nodes.context.max,'131072');
});

test('DeepSeek quick context previews 2K and long windows without auto-apply',async()=>{
  for(const size of [2048,16384,32768,65536,131072]){
    const u=setupPage(false,false,'deepseek41');
    u.context.location.hash='#context='+size;
    u.context.history={replaceState(){}};u.context.requestAnimationFrame=()=>{};
    u.run("state.model.family='deepseek41';state.defaults.context=8192;applyModelCapabilities(state.model);document.getElementById('context').value='8192';previewContext(state)");
    assert.equal(u.calls.filter(c=>c.url==='/api/import').length,0);
    await u.nodes['context-apply'].onclick();
    assert.equal(u.calls.find(c=>c.url==='/api/import').body.context,size);
  }
});

test('context preview only commits to the same unchanged service after confirmation',async()=>{
  for(const action of ['cancel','edited','changed','offline','confirm']){
    const u=setupPage();
    u.context.location.hash='#context=131072';
    u.context.history={replaceState(){}};
    u.context.requestAnimationFrame=()=>{};
    u.run('previewContext(state)');
    assert.equal(Number(u.nodes.context.value),32768);
    if(action==='edited'||action==='cancel')u.nodes.context.value='16384';
    if(action==='changed')u.nodes['model-path'].value='E:/other';
    if(action==='offline')u.run('invalidateStatus()');
    await u.nodes[action==='cancel'?'context-cancel':'context-apply'].onclick();
    const posts=u.calls.filter(x=>x.url==='/api/import');
    assert.deepEqual(posts.map(x=>x.body.context),action==='confirm'?[131072]:[]);
    if(action==='cancel'||action==='edited')assert.equal(u.nodes.context.value,'16384');
  }
});

test('lost model switch status hides stale API and chat links, explicit rejection preserves them',async()=>{
  for(const mode of ['lost','post','rejected','legacy']){
    const u=setupPage(mode==='legacy'),fetch=u.context.fetch;
    u.run("render({...state,api_connection:{model_id:'old',base_url:'http://127.0.0.1:8080/v1'}})");
    u.context.fetch=async(url,options)=>{
      if(url==='/api/status'||(mode==='post'&&url==='/api/import'))throw Error('offline');
      if(mode==='rejected'&&url==='/api/import')return {ok:false,json:async()=>({error:'invalid input'})};
      return fetch(url,options);
    };
    u.nodes['model-path'].value='E:/new';
    await u.run('importSelectedModel()');
    assert.equal(!!u.nodes['top-chat'].href,mode==='rejected');
    assert.equal(u.nodes['api-model-id'].value,mode==='rejected'?'old':'');
    if(mode==='rejected')continue;
    assert.equal(u.nodes['status-badge'].textContent,'连接中断');
    u.context.fetch=fetch;
    u.context.setTimeout=()=>{}; // Run a single recovery poll, not the repeating browser timer.
    await u.run('poll()');
    assert.equal(u.nodes['error-box'].hidden,true);
    assert.equal(!!u.run('state.statusLost'),false);
  }
});

test('regenerate after failed ASR or subtitle parsing never sends a silent visual-only request',async()=>{
  for(const asr of [true,false]){
    const ui=seventeenthHistoryUI();
    await ui.run("addVideo({name:'single.mp4',size:100})");
    ui.fields['video-asr-enabled'].checked=asr;
    if(!asr)ui.fields['video-timed-transcript'].value='invalid';
    const original=ui.context.fetch;
    ui.context.fetch=async (url,options)=>{
      if(url==='v1/video/transcribe'||url==='v1/asr/transcript/parse')
        return {ok:false,json:async()=>({error:{message:'fixture failure'}})};
      if(url.startsWith('v1/asr/'))return {ok:true,json:async()=>({})};
      return original(url,options);
    };
    await ui.run('send()');
    const error=ui.context.messages[1].error;
    assert.ok(error);
    ui.calls.length=0; // Ignore the initial video sampling request.
    assert.equal(await ui.run('regenerateAt(1)'),false);
    assert.equal(ui.context.messages[1].error,error);
    assert.equal(ui.calls.length,0);
  }
});

test('single video keeps full timed dialogue or reports the budget before inference',async()=>{
  for(const length of [200,1500,6500]){
    const ui=seventeenthHistoryUI();
    await ui.run("addVideo({name:'clip.mp4',size:100})");
    const original=ui.context.fetch;
    const parsed={contract_version:1,timeline:'input',status:'complete',
      cues:[{id:'line1',start_s:1,end_s:7,text:'甲'.repeat(length)+'TAIL'}]};
    ui.context.fetch=async(url,opts)=>url==='v1/asr/transcript/parse'?
      {ok:true,json:async()=>parsed}:original(url,opts);
    ui.fields['video-timed-transcript'].value='cue';
    await ui.run('send()');
    const request=ui.calls.find(c=>c.url==='v1/chat/completions');
    assert.match(ui.fields['video-speech-srt'].value,/TAIL/);
    if(length<6000){
      assert.match(JSON.stringify(request.body),/TAIL/);
      assert.equal(ui.context.messages[0].speechPending,undefined);
    }else{
      assert.equal(request,undefined);
      assert.match(ui.context.messages[1].error,/全程分段/);
      assert.equal(ui.run('regenerateAt(1)'),false);
    }
  }
});

test('replacing a failed video does not send the failed clip or its empty assistant turn',async()=>{
  const ui=seventeenthHistoryUI();
  await ui.run("addVideo({name:'old.mp4',size:100})");
  const original=ui.context.fetch;
  ui.context.fetch=async(url,opts)=>url==='v1/asr/transcript/parse'?
    {ok:false,json:async()=>({error:{message:'bad timestamp'}})}:original(url,opts);
  ui.fields['video-timed-transcript'].value='bad';
  ui.fields.input.value='old video';
  await ui.run('send()');
  assert.ok(ui.context.messages[1].error);
  ui.context.fetch=original;
  await ui.run("addVideo({name:'new.mp4',size:100})");
  ui.fields.input.value='new video';
  ui.fields['video-timed-transcript'].value='fixed';
  await ui.run('send()');
  const request=ui.calls.find(c=>c.url==='v1/chat/completions');
  assert.equal(request.body.messages.length,1);
  assert.equal(request.body.messages[0].content.filter(c=>c.type==='strata_video').length,1);
  assert.match(JSON.stringify(request.body),/new video/);
  assert.doesNotMatch(JSON.stringify(request.body),/old video/);
  assert.equal(ui.context.messages.length,4);
});

test('12 second resume cannot reuse a summary of the first six seconds',async()=>{
  const plan=V.plan({source:{duration_s:12}},{sampling_fps:1,max_frames:6});
  const resume={phase:'observe',notes:[{start_s:0,end_s:6,frames:1,text:'first'}],
    times:[1],empty_segments:0,evidence:'first'};
  const result=await V.run({plan,resume,
    sample:async s=>({part:{frames:[{source_timestamp_s:7}]},manifest:{source:{time_origin_s:0},sampling:s}}),
    observe:async()=>'second',merge:async x=>x});
  assert.equal(result.notes.length,2);
  assert.match(result.evidence,/first[\s\S]*second/);
  const complete=await V.run({plan,resume:{notes:result.notes,times:[1,7],evidence:'complete legacy summary'}});
  assert.equal(complete.evidence,'complete legacy summary');
});

test('SSE terminal marker releases the composer before EOF and ignores any trailing data',async()=>{
  for(const mode of ['wait','duplicate','invalid']){
    const u=videoPage();installChat(u);
    const raw='data: {"choices":[{"delta":{"content":"answer"}}]}\n\ndata: [DONE]\n\n';
    const wire=mode==='wait'?raw:mode==='duplicate'?raw+raw:raw.replace('data: [DONE]','data: {broken\n\ndata: [DONE]');
    let end,reads=0;
    const reader={read:async()=>{
      if(++reads===1)return {done:false,value:new TextEncoder().encode(wire)};
      return mode==='wait'?new Promise(resolve=>end=resolve):{done:true};
    }};
    u.context.fetch=async()=>({ok:true,body:{getReader:()=>reader}});
    const sending=u.run('send()');
    await new Promise(resolve=>setImmediate(resolve));
    const waiting=!!u.context.busy;
    end?.({done:true});await sending;
    assert.equal(waiting,false);
    assert.equal(reads,1);
    assert.equal(u.context.messages[1].text,'answer');
    assert.equal(!!u.context.messages[1].incomplete,mode==='invalid');
  }
});

test('start stop and prepare are single-flight until a fresh service state arrives',async()=>{
  for(const name of ['start','stop','prepare']){
    const u=setupPage();
    if(name!=='stop')u.run("render({...state,running:false,job:{state:'idle'}})");
    const queue=[];
    u.context.fetch=async()=>new Promise(resolve=>queue.push(resolve));
    const action=u.nodes[name].onclick,one=action(),two=action();
    assert.equal(queue.length,1);
    assert.equal(u.nodes[name].disabled,true);
    assert.equal(!!u.nodes['top-chat'].href,false);
    queue[0]({ok:true,json:async()=>({accepted:true})});
    await Promise.all([one,two]);
    assert.equal(u.nodes[name].disabled,true);
    assert.equal(!!u.nodes['top-chat'].href,false);
    u.run("render({...state,running:false,job:{state:'idle'}})");
    assert.equal(u.nodes[name].disabled,false);
  }
});

test('lost API-save response invalidates endpoints, a definite refusal does not',async()=>{
  for(const rejected of [true,false]){
    const u=setupPage();
    u.run("render({...state,api_connection:{model_id:'old',base_url:'http://127.0.0.1:8080/v1'}})");
    u.context.fetch=async()=>{
      if(rejected)return {ok:false,json:async()=>({error:'rejected'})};
      throw Error('offline');
    };
    await u.nodes['network-form'].onsubmit({preventDefault(){}});
    assert.equal(!!u.nodes['top-chat'].href,rejected);
    assert.equal(!!u.nodes['api-model-id'].value,rejected);
    assert.match(u.nodes['network-save-status'].textContent,rejected?/未保存/:/无法确认/);
  }
});

test('fractional video plans end at the exact requested bound even after nine segments',()=>{
  const settings={max_frames:16,sampling_fps:30,start_s:.1};
  const p=V.plan({source:{duration_s:4.9}},settings);
  assert.equal(p.segments.length,9);
  assert.equal(p.segments.at(-1).end_s,4.9);
  for(let i=1;i<p.segments.length;i++)assert.equal(p.segments[i].start_s,p.segments[i-1].end_s);
  assert.throws(()=>V.plan({source:{duration_s:4.9}},{...settings,start_s:NaN}));
});

test('timed dialogue ignores rounding noise without discarding a real overlap',async()=>{
  const cue={id:'s1',start_s:1.2,end_s:1.5,text:'hello',requires_review:true};
  const value={contract_version:1,timeline:'input',status:'complete',cues:[cue]};
  const edge=.4+16/20;
  assert.equal(S.overlap(value,.4,edge).length,0);
  assert.equal(S.overlap(value,edge,2).length,1);
  assert.equal(S.overlap(value,.4,edge+.00001).length,1);
  assert.match(await thirteenthASR(value),/请复核/);
});

test('Qwen4 frame-only packs restore their own media mode and keep explicit context through DeepSeek',()=>{
  const ui=setupPage(),n=ui.nodes;
  const pick=(path,mode)=>ui.run('applyModelCapabilities('+JSON.stringify({family:'qwen4-35b-a3b',path,
    shape_engine:true,vision_available:true,qwen4_temporal:false,qwen4_saved_mode:mode,qwen4_saved_context:8192})+')');
  const ds=()=>ui.run("applyModelCapabilities({family:'deepseek41',path:'DS'})");
  pick('A','text');assert.equal(n.vision.value,'no');
  pick('B','frames');assert.equal(n.vision.value,'cpu');
  n.vision.value='no';pick('B','frames');assert.equal(n.vision.value,'no');
  ui.run('state.context_explicit=true;state.defaults.context=4096');
  n.context.value='4096';ds();pick('C','frames');assert.equal(n.context.value,'4096');
  ui.run('state.context_explicit=false');
  n.context.value='65536';n.context.oninput();ds();assert.equal(n.context.value,'8192');
  pick('D','text');assert.equal(n.context.value,'65536');
  assert.equal(n['native-video'].checked,false);
});

test('engine install locks service actions until an authoritative poll after acceptance',async()=>{
  const p=sixteenthSetupRequests(),n=p.ui.nodes;
  const plan=p.inspect();p.reply(0,p.plan('engine'));await plan;
  const old=p.ui.run('poll()'), ready=p.ui.run('({...state})');
  const install=p.install();
  assert.equal(n.stop.disabled,true);
  assert.equal(n.save.disabled,true);
  p.reply(2,{accepted:true});await install;
  p.reply(1,ready);await old;
  assert.equal(n.stop.disabled,true);
  assert.equal(n['shape-plan'].disabled,true);
  const fresh=p.ui.run('poll()');p.reply(3,ready);await fresh;
  assert.equal(n.stop.disabled,false);
  assert.equal(n['shape-plan'].disabled,false);
  assert.equal(n['shape-install-go'].disabled,true);
});

test('Glimmer Comfy file stays text-only and preserves the selected local queue on submit',async()=>{
  const ui=setupPage(),orig=ui.context.fetch;
  const model={family:'glimmer',glimmer:'comfy',shape_engine:true,path:'E:\\new.safetensors',
               api_model_id:'glimmer-comfy-test',vision_available:false,draft_available:true};
  ui.context.fetch=async (url,options)=>url==='/api/check' ? {ok:true,json:async()=>({model})} : orig(url,options);
  ui.nodes['model-path'].value=model.path;
  ui.run('applyModelCapabilities('+JSON.stringify(model)+')');
  const n=ui.nodes;
  assert.equal(n['shape-install'].hidden,true);
  assert.equal(n['glimmer-options'].hidden,false);
  assert.equal(n['glimmer-draft'].checked,false);
  assert.equal(n['context'].value,'4096');
  n['glimmer-draft'].checked=true;
  n['comfy-port'].value='8199';
  await ui.run('importSelectedModel()');
  const body=ui.calls.find(c=>c.url==='/api/import').body;
  assert.equal(body.comfy_port,8199);
  assert.equal(body.glimmer_draft,'on');
  assert.equal(body.vision,'no');
  assert.equal(body.native_video,false);
  assert.ok(!('qwen4_mtp' in body) && !('speed' in body));
});
test('Glimmer GGUF refuses missing draft, keeps engine installation and never shows native video',()=>{
  const ui=setupPage();
  ui.run("applyModelCapabilities({path:'gguf',family:'glimmer',glimmer:'gguf',shape_engine:true,vision_available:true,draft_available:false})");
  assert.equal(ui.nodes['glimmer-comfy'].hidden,true);
  assert.equal(ui.nodes['glimmer-draft'].disabled,true);
  assert.equal(ui.nodes['shape-install'].hidden,false);
  assert.equal(ui.nodes['native-video'].disabled,true);
  ui.run("applyModelCapabilities({path:'qwen',family:'qwen'})");
  assert.equal(ui.nodes['glimmer-options'].hidden,true);
});
