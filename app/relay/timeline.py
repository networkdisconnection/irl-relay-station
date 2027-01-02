"""把事件整理成時間軸：同一種切換在 5 分鐘內重複發生，合併成一筆。

例如「20:41–20:46 訊號不穩 4 次，共 1 分 20 秒」。
"""
ENDS = {'weak': 'fine', 'lost': 'on', 'late': 'on', 'frozen': 'fine', 'noobs': 'obs', 'noprog': 'prog'}
QUIET = {'fine', 'obs', 'prog'}
GAP = 300


def timeline(events):
    """events 由舊到新：(時間, 種類, 內容)。回傳由新到舊。"""
    out, waiting = [], {}
    for at, kind, info in events:
        for start, end in ENDS.items():
            if kind == end and start in waiting:
                item = waiting.pop(start)
                item['to'], item['secs'] = at, item['secs'] + at - item.pop('_from')
        if kind in QUIET:
            continue
        last = out[-1] if out else None
        if kind in ENDS and last and last['kind'] == kind and at - last['to'] <= GAP:
            last['n'] += 1
            last['to'], last['_from'] = at, at
            waiting[kind] = last
            continue
        item = {'at': at, 'to': at, 'kind': kind, 'n': 1, 'secs': 0, 'info': info}
        if kind in ENDS:
            item['_from'] = at
            waiting[kind] = item
        elif kind == 'on' and last and last['kind'] in ('lost', 'late') and last['to'] == at:
            continue                              # 斷訊之後連回來，已經算在上一筆的時間裡
        out.append(item)
    for item in out:
        item.pop('_from', None)
    return out[::-1]
