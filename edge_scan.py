r"""edge_scan.py — find the account's playable edge ("book edge") from the
phone's own PocketFM cache. NO web session, NO account credentials needed.

Method:
  The Android app's episode-list responses are served by
  api.pocketfm.com/v3/content/show.get_episodes (~20 stories per page) and cached
  by OkHttp under /data/data/com.radio.pocketfm/cache/HttpCache as sibling pairs:
  `<key>.0` = request/response metadata (contains the request URL),
  `<key>.1` = gzip-JSON body. Within one body:
      row inside the playable edge -> video_url_enc_fb present
      row past the edge            -> NO video_url_enc_fb (coins_required usually set;
                                      is_locked usually set too but is NOT reliable —
                                      gated rows were seen carrying coins_required
                                      with no is_locked flag at all)
  The discriminator is the ABSENCE of video_url_enc_fb. The BOOK EDGE = the last
  story WITH a fb url before the first story without one, taken in the app's own
  global order (seq_number, fallback natural_sequence_number; audio-type rows are
  excluded from the walk — they are the old-edition audio, not book content), using
  each story's verdict from the NEWEST cached body that contains it (the cache keeps
  pages from different days; older ones lie about rows that unlocked since —
  newest-body-wins resolves this).

Usage (any machine with adb + a logged-in phone; root preferred):
  python3 edge_scan.py                          # auto: one attached device, pull + scan
  python3 edge_scan.py --show <show_hash> --json edge.json
                                                # scan one show; write the
                                                # machine-readable boundary JSON
                                                # (the contract adwatch.py reads)
  python3 edge_scan.py --list-shows             # list the shows cached on the
                                                # phone (feeds the series selector)
  python3 edge_scan.py --tar httpcache.tar      # scan a tar pulled elsewhere:
      adb exec-out su -c "tar cf - -C /data/data/com.radio.pocketfm/cache HttpCache" > httpcache.tar
  python3 edge_scan.py --out edge.json          # also dump the per-story state map

Freshness: the cache only knows what the app's list fetched recently. If the
boundary is older than --stale-hours (default 24), open the show's episode list in
the app once and scroll to the frontier region (pages cache as you scroll), then
re-pull and re-scan — that is the entire "UI interaction" this method needs.

Requires only the Python standard library. Root (`su`) is used for the cache
pull, read-only, when options.root is on in config.json or --root is given;
otherwise the pull only works when adbd itself is root. The ExoPlayer DB is NOT needed (that records what was
downloaded, not what is allowed).
"""
import argparse, gzip, io, json, os, re, subprocess, sys, tarfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config

PKG = 'com.radio.pocketfm'
CACHE_PARENT = f'/data/data/{PKG}/cache'   # -C parent; the member is 'HttpCache'
LIST_URL_MARK = 'show.get_episodes'


def pick_serial():
    r = subprocess.run(['adb', 'devices'], capture_output=True, text=True, timeout=30)
    devs = [l.split()[0] for l in r.stdout.splitlines()[1:] if l.strip().endswith('device')]
    if not devs:
        sys.exit('no adb device attached. Plug in / `adb connect <ip:5555>` first, '
                 'or pull the tar manually:\n'
                 f'  adb exec-out su -c "tar cf - -C {CACHE_PARENT} HttpCache" > httpcache.tar\n'
                 'then run:  python3 edge_scan.py --tar httpcache.tar')
    if len(devs) > 1:
        sys.exit('multiple adb devices attached (%s) - pass --serial' % ', '.join(devs))
    return devs[0]


def adb_pull_tar(serial, use_root):
    # binary pull MUST use exec-out: `adb shell` allocates a PTY and translates
    # LF->CRLF, corrupting the tar stream. A freshly started adb daemon can flake
    # the first exec-out (rc 0 but a truncated/garbage stream), so validate the
    # stream is really a tar and retry.
    base = ['adb'] + (['-s', serial] if serial else []) + ['exec-out']
    cmds = [[f'tar cf - -C {CACHE_PARENT} HttpCache']]  # works if adbd is root
    if use_root:
        cmds.insert(0, ['su', '-c', f'tar cf - -C {CACHE_PARENT} HttpCache'])
    last_err = 'no attempt'
    for attempt in range(5):
        for cmd in cmds:
            r = subprocess.run(base + cmd, capture_output=True, timeout=300)
            if r.returncode == 0 and len(r.stdout) > 1024:
                try:
                    with tarfile.open(fileobj=io.BytesIO(r.stdout), mode='r:') as tf:
                        tf.getmembers()
                    return r.stdout, cmd[0]
                except Exception as e:
                    last_err = f'stream not a valid tar ({str(e)[:60]})'
                    continue
            last_err = (r.stderr.decode('utf-8', errors='replace')[:150]
                        if r.stderr else
                        f'rc={r.returncode}, {len(r.stdout)} B, '
                        f'head={r.stdout[:60]!r}')
            if not use_root and b'permission denied' in (r.stdout[:1024] + r.stderr).lower():
                sys.exit("the phone does not allow reading PocketFM's cache "
                         'without root (the root option is off)')
        time.sleep(3)
    sys.exit(f'cache pull failed after retries: {last_err}')


def load_bodies(tar_bytes):
    """-> bodies: list of (mtime, stories) for episode-list pages only.
    Pages are picked by their `.0` sibling's request URL (show.get_episodes),
    falling back to shape sniffing (JSON with a non-empty stories list)."""
    urls = {}
    bodies = []
    tf = tarfile.open(fileobj=io.BytesIO(tar_bytes), mode='r:*')
    for m in tf.getmembers():
        if m.name.endswith('.0'):
            data = tf.extractfile(m).read()
            if data[:2] == b'\x1f\x8b':
                try: data = gzip.decompress(data)
                except Exception: pass
            mm = re.search(rb'https?://[^\s"\'\\]+', data)
            if mm:
                urls[m.name[:-2]] = mm.group(0).decode('ascii', errors='replace')
    for m in tf.getmembers():
        if not m.name.endswith('.1'):
            continue
        url = urls.get(m.name[:-2], '')
        data = tf.extractfile(m).read()
        if data[:2] == b'\x1f\x8b':
            try: data = gzip.decompress(data)
            except Exception: continue
        if LIST_URL_MARK not in url:
            try:
                j = json.loads(data)
            except Exception:
                continue
            res = j.get('result')
            if isinstance(res, list) and res and isinstance(res[0], dict):
                res = res[0]
            if not (isinstance(res, dict) and res.get('stories')):
                continue
        try:
            j = json.loads(data)
        except Exception:
            continue
        res = j.get('result')
        if isinstance(res, list) and res and isinstance(res[0], dict):
            res = res[0]
        stories = (res or {}).get('stories') or []
        if stories:
            bodies.append((m.mtime, stories))
    bodies.sort(key=lambda b: b[0])
    return bodies


def classify(st):
    if st.get('video_url_enc_fb') or st.get('media_url_enc_fb'):
        return 'servable'
    if st.get('is_locked'):
        return 'locked'
    return 'other'


def order_key(st):
    for f in ('seq_number', 'natural_sequence_number'):
        try:
            return int(st.get(f))
        except (TypeError, ValueError):
            continue
    return None


def label(st):
    t = (st.get('story_title') or '')[:36]
    o = order_key(st)
    parts = []
    if o is not None:
        parts.append(f'#{o}')
    try:
        nat = int(st.get('natural_sequence_number'))
        if nat != o:
            # the app DISPLAYS natural_sequence_number as the episode number;
            # seq_number is an internal ordering key that may differ from it
            parts.append(f'app EP {nat}')
    except (TypeError, ValueError):
        pass
    return f"{' '.join(parts) or '#?'} {t!r}"


def se_of(st):
    """(season, episode) parsed from a story-title prefix like 'S3 E52 ...',
    or (None, None) when the title carries no such prefix."""
    m = re.match(r'\s*S(\d+)\s*E(\d+)', st.get('story_title') or '')
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def story_info(st):
    """Machine-readable view of one story row (the --json contract)."""
    s, e = se_of(st)
    try:
        nat = int(st.get('natural_sequence_number'))
    except (TypeError, ValueError):
        nat = None
    return {'season': s, 'episode': e, 'natural': nat,
            'title': (st.get('story_title') or '')[:80]}


def scan_show(show_id, recs, now, stale_hours, sid2seq):
    """recs: story_id -> [(mtime, verdict, story_dict), ...] across all bodies.
    Returns (report lines, edge story_id or None, latest per-story map,
    boundary dict: the --json machine-readable contract)."""
    latest = {sid: max(v, key=lambda x: x[0]) for sid, v in recs.items()}  # (mt, verdict, st)
    conflicts = sum(1 for v in recs.values() if len({c for _, c, _ in v}) > 1)
    rows = sorted(latest.items(),
                  key=lambda kv: (order_key(kv[1][2]) is None, order_key(kv[1][2]) or 0))
    states = [(sid, order_key(st), verdict, st) for sid, (_mt, verdict, st) in rows]

    last_serv, edge, islands, others, n_audio = None, None, [], 0, 0
    for sid, okey, verdict, st in states:
        if (st.get('story_type') or '').lower() == 'audio':
            n_audio += 1        # old-edition audio rows: not part of the video book
            continue
        if verdict == 'servable':
            if edge is None:
                last_serv = (sid, okey, st)
            else:
                islands.append(st)
        elif edge is None:      # first row without a fb url = the boundary
            edge = (sid, okey, st)
        else:
            others += 1         # gated rows past the edge

    if last_serv is None or edge is None:
        return [f'  show {show_id}: no boundary visible in cache '
                f'(only one side of the frontier is cached; open the episode list '
                f'in the app around the frontier once, then re-pull)'], None, latest, \
               {'boundary_found': False, 'last_servable': None,
                'first_gated': None, 'stale': True}

    mtime = max(latest[last_serv[0]][0], latest[edge[0]][0])
    age_h = (now - mtime) / 3600.0
    n_serv = sum(1 for _, _, v, _ in states if v == 'servable')
    lines = [f'  show {show_id}: {len(states)} stories with state '
             f'(servable {n_serv} / gated past edge {others} / '
             f'audio-excluded {n_audio}) | stale verdicts overridden: {conflicts}',
             f'  last servable : {label(last_serv[2])} (story_id {last_serv[0]})']
    coins = edge[2].get('coins_required')
    lock = 'set' if edge[2].get('is_locked') else 'flag absent'
    lines.append(f'  BOOK EDGE     : first gated {label(edge[2])} '
                 f'(no fb url; coins {coins if coins else "?"}, is_locked {lock}, '
                 f'story_id {edge[0]})')
    if islands:
        lines.append('  servable islands past the edge (coin/ad unlocks land anywhere):')
        for st in islands[:6]:
            lines.append(f'    {label(st)} (story_id {st.get("story_id")})')
    cat = []
    for who, rec in (('last servable', last_serv), ('edge', edge)):
        seq = sid2seq.get(rec[0])
        if seq is not None:
            cat.append(f'{who} seq {seq}')
    if cat:
        lines.append('  catalog: ' + ' | '.join(cat))
    if age_h > stale_hours:
        lines.append(f'  WARN: boundary cached {age_h:.1f} h ago (> {stale_hours:g} h) - '
                     'open the episode list in the app once, scroll to the frontier, '
                     're-pull and re-scan')
    boundary = {'boundary_found': True,
                'last_servable': story_info(last_serv[2]),
                'first_gated': story_info(edge[2]),
                'stale': age_h > stale_hours}
    return lines, edge[0], latest, boundary


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--serial', help='adb serial (default: the single attached device)')
    ap.add_argument('--tar', help='already-pulled HttpCache tar to scan instead of pulling')
    ap.add_argument('--episodes-json', help='optional catalog (_episodes_full.json) to '
                    'also report the edge in catalog-seq space')
    ap.add_argument('--out', help='optional JSON dump of the per-story state map')
    ap.add_argument('--show', help='only scan this show (show_id / hash); combined '
                    'with --json this writes the single-show boundary contract')
    ap.add_argument('--json', help='write the single-show boundary JSON here '
                    '(requires --show)')
    ap.add_argument('--list-shows', action='store_true',
                    help='list the shows present in the cache, then exit')
    ap.add_argument('--list-json', help='write the show list as JSON here '
                    '(implies --list-shows)')
    ap.add_argument('--root', action='store_true',
                    help='read the cache with su, even if the root option is off')
    ap.add_argument('--stale-hours', type=float, default=24.0)
    a = ap.parse_args()
    if a.json and not a.show:
        ap.error('--json requires --show')

    sid2seq = {}
    if a.episodes_json:
        with open(a.episodes_json, encoding='utf-8') as f:
            for e in json.load(f)['episodes']:
                sid2seq[e['story_id']] = e['seq']

    if a.tar:
        with open(a.tar, 'rb') as f:
            tar_bytes = f.read()
        src = a.tar
    else:
        serial = a.serial or pick_serial()
        print(f'pulling HttpCache from {serial} ...')
        tar_bytes, mode = adb_pull_tar(
            serial, a.root or config.option(config.load(), 'root'))
        src = f'{serial} (via {mode})'
    print(f'cache: {len(tar_bytes) / 1e6:.1f} MB from {src}')

    bodies = load_bodies(tar_bytes)
    if not bodies:
        sys.exit('no show.get_episodes list pages found in the cache - open the '
                 "show's episode list in the app once, then re-pull")
    print(f'list pages: {len(bodies)} | cached {time.strftime("%m-%d %H:%M", time.localtime(bodies[0][0]))} '
          f'.. {time.strftime("%m-%d %H:%M", time.localtime(bodies[-1][0]))}')

    # per show, per story: every (mtime, verdict, story) seen; newest wins later
    by_show = {}
    for mt, stories in bodies:
        for st in stories:
            sid = st.get('story_id')
            if sid:
                by_show.setdefault(st.get('show_id') or '?', {}) \
                       .setdefault(sid, []).append((mt, classify(st), st))

    now = time.time()

    if a.show:
        keys = [s for s in by_show if s == a.show or a.show in s]
        if not keys:
            sys.exit(f'show {a.show} not found in the cache - open its episode '
                     'list in the app once, then re-pull')
        by_show = {k: by_show[k] for k in keys}

    if a.list_shows or a.list_json:
        entries = []
        for show, recs in sorted(by_show.items()):
            _lines, _edge, _latest, bnd = scan_show(show, recs, now, a.stale_hours, sid2seq)
            titles, seen = [], set()
            for _sid, vs in recs.items():
                t = (max(vs, key=lambda x: x[0])[2].get('story_title') or '').strip()
                if t and t not in seen:
                    seen.add(t)
                    titles.append(t[:60])
            entries.append({'show_id': show, 'stories': len(recs),
                            'titles': titles[:3], 'frontier': bnd})
        if a.list_json:
            with open(a.list_json, 'w', encoding='utf-8') as f:
                json.dump(entries, f, indent=1)
            print(f'show list -> {a.list_json}')
        else:
            for e in entries:
                b = e['frontier']
                ls, fg = b.get('last_servable'), b.get('first_gated')
                edge_s = (f"S{ls['season']} E{ls['episode']}"
                          if ls and ls['season'] is not None
                          else (f"app EP {ls['natural']}" if ls else '?'))
                print(f"{e['show_id']}: {e['stories']} stories | last servable "
                      f"{edge_s}"
                      + (f" | first gated S{fg['season']} E{fg['episode']}" if fg else '')
                      + (f" | e.g. {e['titles'][0]}" if e['titles'] else ''))
        print('PHONE-EDGE-DONE')
        return

    dump = {'source': src, 'scanned': time.strftime('%Y-%m-%d %H:%M:%S'), 'shows': {}}
    for show, recs in sorted(by_show.items()):
        lines, edge_sid, latest, boundary = scan_show(show, recs, now, a.stale_hours, sid2seq)
        print('\n'.join(lines))
        if a.json:
            with open(a.json, 'w', encoding='utf-8') as f:
                json.dump(boundary, f, indent=1)
            print(f'  boundary -> {a.json}')
        dump['shows'][show] = {
            'edge_story_id': edge_sid,
            'edge_catalog_seq': sid2seq.get(edge_sid) if edge_sid else None,
            'stories': {sid: {'title': (st.get('story_title') or '')[:80],
                              'order': order_key(st),
                              'natural': st.get('natural_sequence_number'),
                              'state': verdict,
                              'cached': time.strftime('%Y-%m-%d %H:%M', time.localtime(mt)),
                              'catalog_seq': sid2seq.get(sid)}
                        for sid, (mt, verdict, st) in latest.items()},
        }
    if a.out:
        with open(a.out, 'w', encoding='utf-8') as f:
            json.dump(dump, f, indent=1)
        print(f'state map -> {a.out}')
    print('PHONE-EDGE-DONE')


if __name__ == '__main__':
    main()
