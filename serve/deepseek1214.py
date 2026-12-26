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


def fit_text_history(tok, messages, tools, kwargs, ids, *, capacity, reserve, check):
    """Fit an opt-in 1214 text chat to a real token budget, never a character estimate.

    Keep leading instructions and the current request verbatim. Choose complete
    recent turns, then spend spare room on clearly marked, same-role excerpts.
    There is no second generation, no file writes and no edits to browser history.
    """
    target = capacity - reserve
    if (len(ids) <= target or capacity < 1 or not messages or messages[-1]['role'] != 'user'
            or any(not isinstance(m.get('content'), str) for m in messages)):
        return messages, ids, None
    start = 0
    while start < len(messages) and messages[start]['role'] in ('system', 'developer'):
        start += 1
    if (start >= len(messages) or messages[start]['role'] != 'user'
            or any(m['role'] not in ('user', 'assistant', 'tool') for m in messages[start:])):
        return messages, ids, None
    # Only cut after a final assistant response. Never separate a call from
    # its result, or discard a run of user messages that has not been answered.
    cuts = [start] + [i for i in range(start + 1, len(messages))
                      if messages[i]['role'] == 'user' and messages[i-1]['role'] == 'assistant'
                      and not messages[i-1].get('tool_calls')]
    if len(cuts) == 1:
        return messages, ids, None
    head = messages[:start]

    def measure(turns):
        check()
        result, media = encode(tok, turns, tools, kwargs)
        if media:
            raise ValueError('History compaction only supports text')
        return result

    # Every tested candidate is rendered by the same tokenizer/template as
    # generation. Search by whole turns, not one render per expired message.
    lo, hi = 0, len(cuts) - 1
    kept_ids = measure(head + messages[cuts[hi]:])
    while hi - lo > 1:
        mid = (lo + hi) // 2
        attempt = measure(head + messages[cuts[mid]:])
        if len(attempt) <= target:
            hi, kept_ids = mid, attempt
        else:
            lo = mid
    if len(kept_ids) >= len(ids):
        return messages, ids, None

    tail = messages[cuts[hi]:]
    excerpts = {}
    whole_earlier = 0
    # Keep the first user's brief and recent context when possible. Do not
    # quote reasoning, tool payloads, or turn them into system instructions.
    for index in dict.fromkeys((0, hi-1, max(0, hi-2))):
        if len(kept_ids) >= target:
            break
        turn = messages[cuts[index]:cuts[index+1]]
        if (len(turn) != 2 or [m['role'] for m in turn] != ['user', 'assistant']
                or any(m.get('tool_calls') or not m['content'].strip() for m in turn)):
            continue
        def excerpt(m):
            text = m['content']
            if len(text) > 192:
                text = text[:128] + '\n[…摘录 / excerpt…]\n' + text[-64:]
            return {'role': m['role'], 'content': text}
        quote = [excerpt(m) for m in turn]
        whole = all(a['content'] == b['content'] for a, b in zip(quote, turn))
        if whole and index != 0:
            continue
        proposal = {**excerpts, index: quote}
        trial = measure(head + [m for i in sorted(proposal) for m in proposal[i]] + tail)
        if len(trial) <= target:
            excerpts, kept_ids = proposal, trial
            whole_earlier += int(whole)
    kept = head + [m for i in sorted(excerpts) for m in excerpts[i]] + tail
    return kept, kept_ids, {
        'original_tokens': len(ids), 'prompt_tokens': len(kept_ids),
        'omitted_turns': hi - len(excerpts), 'excerpt_turns': len(excerpts) - whole_earlier,
        'retained_earlier_turns': whole_earlier,
        'recent_turns': len(cuts) - 1 - hi, 'remaining_tokens': max(0, capacity - len(kept_ids)),
        'reserved_tokens': reserve,
    }
