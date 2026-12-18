from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from contexts.session_web import RequestError
from contexts.viewer import LibraryViewer


class LibraryViewerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.viewer = LibraryViewer(self.root, self.root / 'missing-home')

    def append(self, context, session, seq, text, kind='user.message'):
        path = self.root / context / 'sessions' / session / 'events.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as stream:
            event = dict(seq=seq, event_id=f'{context}-{session}-{seq}',
                         ts=f'2026-01-01T01:00:{seq:02}Z', kind=kind, payload={'text': text})
            stream.write(json.dumps(event) + '\n')

    def get(self, path, **params):
        return json.loads(self.viewer.route(path, urlencode(params)))

    def test_events_and_links_follow_context_and_session(self):
        self.append('alpha', 'first', 1, 'one')
        self.append('alpha', 'second', 1, 'two')
        self.append('beta', 'first', 1, 'three')
        for context, session, body in [('alpha', 'first', 'one'), ('beta', 'first', 'three'), ('alpha', 'second', 'two')]:
            select = dict(context=context, session=session)
            model = self.get('/api/session', **select)
            self.assertEqual(model['selection'], dict(select, source='recorded', edition='latest'))
            self.assertEqual(self.get('/api/events', **select)['items'][0]['preview'], body)
            self.assertEqual(self.get('/api/evidence/' + session + '/1', **select)['text'], body)
        with self.assertRaises(RequestError) as error:
            self.get('/api/evidence/second/1', context='alpha', session='first')
        self.assertEqual(error.exception.status, 404)

    def test_write_target_is_a_separately_verified_basename(self):
        journal = self.root / 'alpha/sessions/s/events.jsonl'
        journal.parent.mkdir(parents=True)
        def command(seq, script):
            item = dict(type='commandExecution', command=['/bin/zsh', '-lc', script],
                        exitCode=0, aggregatedOutput='OUTPUT_PRIVATE')
            return json.dumps(dict(seq=seq, event_id=str(seq), ts=f'2026-01-01T01:00:0{seq}Z',
                                   kind='item.completed', payload=dict(item=item))) + '\n'
        first = command(1, "q=/tmp; cat > project/tool.py <<'PY'\nprint(1)\nPY")
        second = command(2, "cat ~/.codex/sessions/rollout-test.jsonl; cat >> a.md <<'E'\nE")
        journal.write_text(first + second)
        view = self.get('/api/session')
        self.assertNotIn('tool.py', json.dumps(view))
        self.assertEqual(view['agents'][0]['events'][0]['fileAction'], 'Write Python file')
        params = dict(view=view['viewVersion'], field='target')
        self.assertEqual(self.get('/api/evidence/s/1', **params), {'target': 'tool.py'})
        self.assertEqual(self.get('/api/evidence/s/2', **params), {'target': None})
        journal.write_text(first.replace('tool.py', 'more.py') + second)
        with self.assertRaises(RequestError) as caught:
            self.get('/api/evidence/s/1', **params)
        self.assertEqual(caught.exception.status, 409)

    def test_newest_first_filter_and_explicit_refresh(self):
        self.append('alpha', 's', 1, 'old')
        self.append('alpha', 's', 2, 'closed', 'session.ended')
        self.append('alpha', 's', 3, 'new')
        self.assertEqual(self.get('/api/events', limit=1)['items'][0]['seq'], 3)
        rows = self.get('/api/events', kind='user', limit=1, offset=1)
        self.assertEqual((rows['total'], rows['items'][0]['seq']), (2, 1))
        previous = self.get('/api/session')['viewVersion']
        self.append('alpha', 's', 4, 'just added')
        self.assertEqual(self.get('/api/session')['eventCount'], 3)
        updated = self.get('/api/session', refresh=1)
        self.assertEqual(updated['eventCount'], 4)
        self.assertIn('just added', json.dumps(updated['story']))
        self.assertNotIn('just added', json.dumps(self.get('/api/session', view=previous)['story']))
        self.assertEqual(self.get('/api/events', view=previous)['total'], 3)
        with self.assertRaises(RequestError):
            self.get('/api/evidence/s/4', view=previous)
        self.append('new', 'another', 1, 'a new context')
        lib = self.get('/api/library', refresh=1)
        self.assertEqual({c['id'] for c in lib['contexts']}, {'alpha', 'new'})

    def test_empty_library_and_invalid_selections(self):
        self.assertIsNone(self.get('/api/library')['defaultSelection'])
        self.append('alpha', 's', 1, 'hello')
        self.get('/api/library', refresh=1)
        for path, params, status in [
                ('/api/session', {'context': 'alpha'}, 400),
                ('/api/session', {'context': '../bad', 'session': 's'}, 404),
                ('/api/session', {'source': 'hook'}, 404),
                ('/api/session', {'edition': 'snapshot'}, 400),
                ('/api/events', {'limit': '1000'}, 400),
                ('/api/events', {'agent': 'another'}, 404),
                ('/api/evidence/s/2', {}, 404)]:
            with self.subTest(path=path, params=params), self.assertRaises(RequestError) as error:
                self.get(path, **params)
            self.assertEqual(error.exception.status, status)
        self.assertIsNone(self.viewer.route('/records/alpha', ''))
        with self.assertRaises(RequestError):
            self.viewer.route('/api/session', 'session=s&session=s')

    def test_event_phases_match_precise_boundaries_and_clamp_after_filters(self):
        for seq in range(1, 6):
            self.append('ctx', 's', seq, str(seq), 'note' if seq == 3 else 'user.message')
        start = '2026-01-01T01:00:01.000Z'
        middle = '2026-01-01T09:00:02.000001+08:00'
        end = '2026-01-01T01:00:05.000Z'
        story = {'phases': [{'start': stamp} for stamp in (start, middle, end)]}
        with patch('contexts.viewer_detail.automatic_story', return_value=story):
            self.get('/api/session')
        for phase, expected in ((start, [2, 1]), (middle, [4, 3]), (end, [5])):
            result = self.get('/api/events', phase=phase)
            self.assertEqual([item['seq'] for item in result['items']], expected)
        params = dict(phase=middle, agent='s', kind='user', offset=10, limit=1)
        self.assertEqual(self.get('/api/events', **params)['items'], [])
        page = self.get('/api/events', **params, clamp=1)
        self.assertEqual((page['offset'], page['total'], page['items'][0]['seq']), (0, 1, 4))
        self.assertEqual(self.get('/api/events', offset=5, limit=2, clamp=1)['offset'], 4)
        empty = self.get('/api/events', phase=end, kind='assistant', offset=5, clamp=1)
        self.assertEqual((empty['total'], empty['offset'], empty['items']), (0, 0, []))
        with self.assertRaises(RequestError) as caught:
            self.get('/api/events', phase='unknown')
        self.assertEqual(caught.exception.status, 400)

    def test_pinned_view_survives_prefix_extension_but_rejects_rewritten_event(self):
        self.append('ctx', 's', 1, 'old')
        model = self.get('/api/session')
        pinned = dict(model['selection'], view=model['viewVersion'])
        path = self.root / 'ctx' / 'sessions' / 's' / 'events.jsonl'
        newer = path.with_suffix('.incoming')
        newer.write_bytes(path.read_bytes())
        newer.replace(path)
        self.append('ctx', 's', 2, 'more')
        self.viewer.catalog_time -= 60
        with patch('contexts.viewer.catalog', side_effect=AssertionError('unneeded catalog scan')):
            self.assertEqual(self.get('/api/evidence/s/1', **pinned)['text'], 'old')
            self.assertEqual(self.get('/api/events', **pinned)['total'], 1)
        # Same seq, visible type, event ID, timestamps and serialized length.
        path.write_bytes(path.read_bytes().replace(b'"old"', b'"new"'))
        with self.assertRaises(RequestError) as page:
            self.get('/api/events', **pinned)
        self.assertEqual(page.exception.status, 409)
        with self.assertRaises(RequestError) as caught:
            self.get('/api/evidence/s/1', **pinned)
        self.assertEqual(caught.exception.status, 409)
        updated = self.get('/api/session', refresh=1)
        self.assertIn('new', json.dumps(updated['story']))

    def test_pending_session_does_not_block_other_sessions_or_duplicate_builds(self):
        self.append('ctx', 'slow', 1, 'slow')
        self.append('ctx', 'quick', 1, 'quick')
        started, release = Event(), Event()
        build = self.viewer._build_view
        def load(key, *args):
            if key[1] == 'slow':
                started.set()
                self.assertTrue(release.wait(5))
            return build(key, *args)

        with patch.object(self.viewer, '_build_view', side_effect=load) as calls, ThreadPoolExecutor(3) as pool:
            slow = pool.submit(self.get, '/api/session', context='ctx', session='slow')
            try:
                self.assertTrue(started.wait(2))
                same = pool.submit(self.get, '/api/session', context='ctx', session='slow')
                quick = pool.submit(self.get, '/api/session', context='ctx', session='quick')
                self.assertEqual(quick.result(timeout=2)['root'], 'quick')
            finally:
                release.set()
            self.assertEqual(slow.result()['viewVersion'], same.result()['viewVersion'])
            self.assertEqual(calls.call_count, 2)

    def test_failed_refresh_preserves_pinned_view_and_eviction_requires_reopening(self):
        self.append('ctx', 's', 1, 'saved')
        model = self.get('/api/session')
        pinned = dict(model['selection'], view=model['viewVersion'])
        path = self.root / 'ctx' / 'sessions' / 's' / 'events.jsonl'
        original = path.read_bytes()
        path.write_bytes(original + b'bad record\n')
        with self.assertRaises(RequestError) as failed:
            self.get('/api/session', refresh=1)
        self.assertEqual(failed.exception.status, 409)
        self.assertFalse(self.viewer.loading)
        self.assertEqual(self.get('/api/evidence/s/1', **pinned)['text'], 'saved')

        path.write_bytes(original)
        for seq in range(2, 10):
            self.append('ctx', 's', seq, 'new')
            latest = self.get('/api/session', refresh=1)
            self.assertEqual(latest['eventCount'], seq)
        for path in ('/api/session', '/api/events', '/api/evidence/s/1'):
            with self.subTest(path=path), self.assertRaises(RequestError) as expired:
                self.get(path, **pinned)
            self.assertEqual(expired.exception.status, 409)
        self.assertEqual(self.get('/api/session')['viewVersion'], latest['viewVersion'])

    def test_unreadable_recording_does_not_hide_healthy_siblings(self):
        self.append('ctx', 'good', 1, 'valid')
        self.append('ctx', 'deep', 1, 'too deep')
        self.append('ctx', 'overflow', 1, 'invalid time range')
        sessions = self.root / 'ctx' / 'sessions'
        (sessions / 'deep' / 'events.jsonl').write_bytes(b'[' * 2048 + b']' * 2048 + b'\n')
        overflow = sessions / 'overflow' / 'events.jsonl'
        overflow.write_text(overflow.read_text().replace('2026-01-01T01:00:01Z', '9999-12-31T23:59:59Z'))
        lib = self.get('/api/library')
        self.assertEqual(len(lib['contexts'][0]['sessions']), 3)
        for sid in ('deep', 'overflow'):
            with self.subTest(sid=sid), self.assertRaises(RequestError) as failed:
                self.get('/api/session', context='ctx', session=sid)
            self.assertEqual(failed.exception.status, 409)
        self.assertEqual(self.get('/api/session', context='ctx', session='good')['eventCount'], 1)

    def test_sensitive_values_in_titles_and_native_agent_names_are_masked_once(self):
        root, child = [f'00000000-0000-0000-0000-{n:012}' for n in (1, 2)]
        for sid in (root, child):
            self.append('codex-' + sid, sid, 1, 'public goal')
        cid = 'codex-' + root
        (self.root / cid / 'context.md').write_text('# Goal password=context_PRIVATE\n')
        home = self.root / 'missing-home'
        home.mkdir()
        with sqlite3.connect(home / 'state_5.sqlite') as db:
            db.execute('CREATE TABLE threads(id, name, agent_path)')
            db.executemany('INSERT INTO threads VALUES (?,?,?)', [
                (root, 'Task api_key=title_PRIVATE', None), (child, None, '/root/Bearer child_PRIVATE')])
            db.execute('CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id)')
            db.execute('INSERT INTO thread_spawn_edges VALUES (?,?)', (root, child))
        lib = self.get('/api/library')
        model = self.get('/api/session', context=cid, session=root)
        self.assertNotIn('_PRIVATE', json.dumps([lib, model]))
        self.assertEqual(model['contextTitle'], 'Goal password=[redacted]')
        self.assertEqual(model['story']['title'], 'Task api_key=[redacted]')
        self.assertEqual([a['name'] for a in model['agents']], ['Task api_key=[redacted]', 'Bearer [redacted]'])

    def test_native_and_hook_keep_distinct_evidence_and_totals(self):
        sid = '00000000-0000-0000-0000-000000000010'
        cid = 'codex-' + sid
        self.append(cid, sid, 1, 'native text')
        self.append(cid, 'hook-' + sid, 1, 'hook text')
        self.append(cid, 'hook-' + sid, 2, 'second')
        lib = self.get('/api/library')
        self.assertEqual(len(lib['contexts'][0]['sessions']), 1)
        for source, body, count in [('native', 'native text', 1), ('hook', 'hook text', 2)]:
            select = dict(context=cid, session=sid, source=source)
            self.assertEqual(self.get('/api/events', **select)['total'], count)
            self.assertEqual(self.get('/api/evidence/' + sid + '/1', **select)['text'], body)

    def test_hook_review_includes_only_children_with_same_source(self):
        ids = ['00000000-0000-0000-0000-00000000000' + str(n) for n in (1, 2, 3)]
        root, middle, leaf = ids
        for sid in ids:
            self.append('codex-' + sid, sid, 1, 'native only')
        for sid, text in ((root, 'parent callback'), (leaf, 'child callback')):
            self.append('codex-' + sid, 'hook-' + sid, 1, text)
        home = self.root / 'missing-home'
        home.mkdir()
        with sqlite3.connect(home / 'state_5.sqlite') as db:
            db.execute('CREATE TABLE threads(id, name)')
            db.executemany('INSERT INTO threads VALUES (?,?)', zip(ids, ('parent', 'middle', 'child')))
            db.execute('CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id)')
            db.executemany('INSERT INTO thread_spawn_edges VALUES (?,?)', [(root, middle), (middle, leaf)])
        pick = dict(context='codex-' + root, session=root, source='hook')
        model = self.get('/api/session', **pick)
        self.assertEqual(model['eventCount'], 2)
        self.assertEqual([(a['id'], a['parent']) for a in model['agents']], [(root, None), (leaf, root)])
        self.assertNotIn('native only', json.dumps(model['story']))
        refs = [r for p in model['story']['phases'] for a in p['agents'] for r in a['refs']]
        self.assertEqual({r['session'] for r in refs}, {root, leaf})
        for r in refs:
            event = self.get('/api/evidence/' + r['session'] + '/' + str(r['seq']), **pick)
            self.assertIn('callback', event['text'])

    def test_native_timeline_describes_only_the_owned_events_in_each_lane(self):
        root, child = [f'00000000-0000-0000-0000-{n:012}' for n in (1, 2)]
        home = self.root / 'missing-home'
        home.mkdir()
        with sqlite3.connect(home / 'state_5.sqlite') as db:
            db.execute('CREATE TABLE threads(id, name)')
            db.executemany('INSERT INTO threads VALUES (?,?)', [(root, 'main'), (child, 'worker')])
            db.execute('CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id)')
            db.execute('INSERT INTO thread_spawn_edges VALUES (?,?)', (root, child))
        for sid, rows in [
            (root, [('user.message', dict(text='Main request'))]),
            (child, [('user.message', dict(text='Task\nassignment')),
                     ('item.started', dict(item=dict(type='commandExecution', command='git diff PRIVATE'))),
                     ('item.completed', dict(item=dict(type='agentMessage', phase='final_answer', text='Done.'))),
                     ('item.completed', dict(item=dict(type='agentMessage', phase='analysis', text='PRIVATE')))]),
        ]:
            path = self.root / ('codex-' + sid) / 'sessions' / sid / 'events.jsonl'
            path.parent.mkdir(parents=True)
            with path.open('w') as stream:
                for seq, (kind, payload) in enumerate(rows, 1):
                    event = dict(seq=seq, event_id=f'{sid}-{seq}', source_id=f'native-import:{seq}',
                                 ts=f'2026-01-01T01:00:{seq:02}Z', kind=kind, payload=payload)
                    stream.write(json.dumps(event) + '\n')
        view = self.get('/api/session', context='codex-' + root, session=root)
        main, worker = view['agents']
        self.assertEqual(main['events'][0]['message'], 'Main request')
        self.assertEqual(worker['events'][0]['message'], 'Task\nassignment')
        self.assertEqual(worker['events'][1]['preview'], 'git diff')
        self.assertEqual(worker['events'][2]['phase'], 'final_answer')
        self.assertEqual(view['eventCount'], 4)
        self.assertNotIn('PRIVATE', json.dumps(view))
        pinned = dict(view['selection'], view=view['viewVersion'])
        page = self.get('/api/events', agent=child, **pinned)
        self.assertEqual([e['seq'] for e in page['items']], [3, 2, 1])
        self.assertNotIn('message', page['items'][0])
        self.assertEqual(self.get('/api/evidence/' + child + '/3', **pinned)['text'], 'Done.')

    def test_claude_main_shows_only_its_imported_children(self):
        sid = '00000000-0000-0000-0000-000000000010'
        cid, child = 'claude-' + sid, 'agent-example'
        self.append(cid, sid, 1, 'Main Claude task')
        self.append(cid, child, 1, 'A child task')
        self.append(cid, child, 2, 'A child note', kind='note')
        self.append(cid, 'recall-' + sid, 1, 'Submitted input')
        self.append(cid, 'independent', 3, 'Separate local task')
        self.append('other', child, 1, 'Another context')
        (self.root / cid / 'context.md').write_text('Imported Claude Code session\n')
        (self.root / cid / '.claude-tree.json').write_text(json.dumps({
            'version': 1, 'root': sid, 'sessions': {
                sid: {'parent': None, 'role': 'main'}, child: {'parent': sid, 'role': 'subagent'},
                'recall-' + sid: {'parent': None, 'role': 'recall'},
                'absent': {'parent': sid, 'role': 'subagent'}}}))
        lib = self.get('/api/library')
        context = next(c for c in lib['contexts'] if c['id'] == cid)
        self.assertEqual(context['title'], 'Main Claude task')
        self.assertEqual(lib['defaultSelection']['session'], sid)
        members = {s['id']: s for s in context['sessions']}
        self.assertNotIn('absent', members)
        self.assertEqual(members[child]['sources'], ['claude'])
        self.assertEqual(members[sid]['sources'], ['claude', 'claude-recall'])
        self.assertNotIn('recall-' + sid, members)
        self.assertEqual(members['independent']['sources'], ['recorded'])
        select = dict(context=cid, session=sid, source='claude')
        model = self.get('/api/session', **select)
        self.assertEqual([(a['id'], a['parent']) for a in model['agents']], [(sid, None), (child, sid)])
        self.assertEqual(model['eventCount'], 3)
        by_agent = {a['session']: a for p in model['story']['phases'] for a in p['agents']}
        self.assertEqual(set(by_agent), {sid, child})
        for session, author in by_agent.items():
            for ref in author['refs']:
                evidence = self.get(f"/api/evidence/{session}/{ref['seq']}", **select)
                self.assertEqual(evidence['eventId'], f"{cid}-{session}-{ref['seq']}")
        child_model = self.get('/api/session', context=cid, session=child)
        self.assertEqual([a['id'] for a in child_model['agents']], [child])
        with self.assertRaises(RequestError):
            self.get('/api/evidence/' + sid + '/1', context=cid, session=child)
        with self.assertRaises(RequestError):
            self.get('/api/evidence/independent/3', **select)
        recall = dict(select, source='claude-recall')
        model = self.get('/api/session', **recall)
        self.assertEqual(model['eventCount'], 1)
        self.assertIn('input history', model['story']['subtitle'])
        self.assertEqual(self.get('/api/evidence/' + sid + '/1', **recall)['text'], 'Submitted input')
        with self.assertRaises(RequestError):
            self.get('/api/evidence/' + child + '/1', **recall)
