"""Strata adapter for the MIT DeepSeek 1214 reference encoder. No checkpoint Python."""
from __future__ import annotations

def render(messages, tools, kwargs):
    from serve.deepseek1214_encoding import encode_messages
    turns=list(messages)
    if tools:
        if not turns or turns[0].get('role')!='system':
            turns.insert(0,{'role':'system','content':''})
        # Both API frontends flatten definitions for the shared parser. The
        # 1214 encoder expects OpenAI envelopes; keep native callers intact.
        definitions = []
        for tool in tools:
            if not isinstance(tool, dict) or not isinstance(tool.get('function', tool), dict):
                raise ValueError('Invalid DeepSeek 1214 tool definition')
            definitions.append(tool if 'function' in tool else {'type':'function', 'function':tool})
        turns[0]={**turns[0],'tools':definitions}
    effort=kwargs.get('reasoning_effort')
    # 1214 names only low / high / max. Preserve OpenAI medium on its numeric scale.
    if effort=='medium':effort=62
    if effort=='xhigh':effort='max'
    off=kwargs.get('enable_thinking') is False or effort in ('none','off')
    if off:effort=None
    try:
        return encode_messages(turns,thinking_mode='chat' if off else 'thinking',
                               reasoning_effort=effort,drop_thinking=kwargs.get('drop_thinking',True),
                               return_multi_modal_data=True)
    except (KeyError,AssertionError,TypeError) as exc:
        raise ValueError('Invalid DeepSeek 1214 message: '+str(exc)) from exc


def literal_spans(prompt):
    # Only tokens written by the reference formatter are allowed to be structural.
    pos=0
    for start,end in sorted(prompt.special_spans):
        if start>pos:yield pos,start
        pos=max(end,pos)
    if pos<len(prompt):yield pos,len(prompt)


def encode(tok,messages,tools,kwargs,*,stop_before=None):
    prompt,media=render(messages,tools,kwargs)
    # Prefix checkpoints and full requests must normalize effort and mark literal
    # special tokens identically. Slicing a _Prompt itself loses its spans.
    text = str(prompt)
    if stop_before is not None:
        text = text.partition(stop_before)[0]
    plain = tuple((a, min(b, len(text))) for a, b in literal_spans(prompt) if a < len(text))
    ids=tok.encode(text,parse_special=True,plain=plain)
    return ids,[item.get('source',item.get('url',item.get('data'))) for item in media['images']]
