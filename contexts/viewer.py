"""Loopback archive browser with opt-in AI reviews for native Codex sessions."""

from bisect import bisect_left
from collections import OrderedDict, defaultdict, deque
from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import sqlite3
from threading import Condition, Lock
from time import monotonic
from urllib.parse import parse_qs, unquote
from uuid import uuid4

from . import task_store
from .archive_metadata import _UUID
from .review_viewer import archive_digest, review_digest
from .stage_store import bind_stages
from .task_review import bind_task_events
from .semantic_store import _selection, load_review, review_available, review_stamp
from .subagent_store import load_reviews as load_worker_reviews, review_stamp as worker_review_stamp
from .session_tree import _KINDS, _date, build_tree
from .session_web import RequestError, _json, _story, evidence_data, http_handler, read_assets, run_server
from .viewer_catalog import catalog
from .viewer_detail import build_detail, describe_tree, open_detail_journal
from .viewer_review import ReviewJobs


_SELECTION = ('context', 'session', 'source', 'edition')


def _query(query):
    try:
        pairs = parse_qs(query, keep_blank_values=True, max_num_fields=12, errors='strict')
    except (ValueError, UnicodeError):
        raise RequestError(400, 'Invalid query') from None
    if any(len(values) != 1 for values in pairs.values()):
        raise RequestError(400, 'Ambiguous query')
    return {k: v[0] for k, v in pairs.items()}


def _review_target(params):
    sid = params.get('session', '')
    if not _UUID.fullmatch(sid) or params != _selection(sid):
        raise RequestError(400, 'Select a native Codex session and its latest recording.')
    return sid


class SessionView:
    def __init__(self, root, model, index, origins):
        self.root, self.index, self.origins = root, index, origins
        self.created = monotonic()
        model['viewVersion'] = uuid4().hex
        self.version = model['viewVersion']
        self.review_digest = review_digest(model['taskReview']) if model.get('taskReview') else None
        self.data = _json(model)
        timeline = sorted((_date(event['at']), agent['id'], event['seq'], event)
                          for agent in model['agents'] for event in agent['events'])
        self.entries = [(sid, event) for _, sid, _, event in reversed(timeline)]
        # Index the same half-open intervals as the chart. Keep the final
        # event even if its timestamp is exactly the last phase's start.
        self.phase_ranges = {}
        end = len(timeline)
        for phase in reversed(model['story']['phases']):
            start = bisect_left(timeline, (_date(phase['start']),))
            self.phase_ranges[phase['start']] = len(timeline) - end, len(timeline) - start
            end = start

    def _read(self, files, stack, sid, seq):
        if seq not in self.index.get(sid, {}):
            raise RequestError(404, 'Event outside the selected session')
        if sid not in files:
            fd = open_detail_journal(self.root, *self.origins[sid])
            stack.callback(os.close, fd)
            files[sid] = fd
        return self.index[sid].read(files[sid], seq)

    def evidence(self, sid, seq, *, target_only=False):
        with ExitStack() as stack:
            record = self._read({}, stack, sid, seq)
        return evidence_data(record, sid, seq, target_only=target_only)

    def events(self, params):
        agent, kind = params.get('agent'), params.get('kind')
        if kind and kind not in _KINDS:
            raise RequestError(400, 'Unknown event kind')
        if agent and agent not in self.index:
            raise RequestError(404, 'Unknown agent')
        def number(name, default, low, high):
            val = params.get(name, default)
            if not re.fullmatch(r'[0-9]{1,10}', val) or not low <= int(val) <= high:
                raise RequestError(400, 'Invalid ' + name)
            return int(val)
        offset = number('offset', '0', 0, 10**10 - 1)
        limit = number('limit', '30', 1, 100)
        rows = self.entries
        if 'phase' in params:
            span = self.phase_ranges.get(params['phase'])
            if span is None:
                raise RequestError(400, 'Unknown phase')
            rows = rows[span[0]:span[1]]
        if agent or kind:
            rows = [(sid, e) for sid, e in rows if (not agent or sid == agent) and (not kind or e['kind'] == kind)]
        if params.get('clamp') == '1' and offset >= len(rows):
            offset = (len(rows) - 1) // limit * limit if rows else 0
        items, files = [], {}
        with ExitStack() as stack:
            for sid, e in rows[offset:offset + limit]:
                # Cached timeline text never substitutes for verifying a requested page.
                self._read(files, stack, sid, e['seq'])
                items.append(dict(session=sid, seq=e['seq'], at=e['at'], kind=e['kind'],
                                  type=e['type'], label=e['label'], preview=e.get('preview', '')))
        return {'offset': offset, 'limit': limit, 'total': len(rows), 'items': items}


class LibraryViewer:
    def __init__(self, root, home, featured=None, story=None, snapshot=None):
        self.root = Path(root).expanduser()
        self.home = Path(home).expanduser() if home is not None else None
        if (story is not None or snapshot is not None) and not featured:
            raise ValueError('--story and --snapshot require --featured-session')
        if story is not None and snapshot is None:
            raise ValueError('a curated library review requires its --snapshot byte limits')
        self.featured, self.story, self.snapshot = featured, story, snapshot
        self.library_lock = Lock()
        self.cache = Condition()
        self.loading = set()
        self.library = None
        self.views = OrderedDict()
        self.recent = {}
        self.jobs = ReviewJobs(self.root)

    def _library(self, refresh=False):
        if self.library is not None and not refresh and monotonic() - self.catalog_time < 15:
            return self.library
        lib = catalog(self.root, self.home)
        self.sessions, self.families = {}, set()
        self.children = defaultdict(list)
        default, featured = None, None
        for context in lib['contexts']:
            if context['parentContext']:
                self.families.update((context['id'], context['parentContext']))
                self.children[context['parentContext']].append(context)
            # A child can be the most recently active member of a Claude tree.
            sessions = sorted(context['sessions'], key=lambda s: s.get('role') != 'main')
            for session in sessions:
                cid, sid = context['id'], session['id']
                self.sessions[cid, sid] = (context, session)
                if session['sources']:
                    choice = {'context': cid, 'session': sid, 'source': session['sources'][0], 'edition': 'latest'}
                    if default is None:
                        default = choice
                    if cid == 'codex-' + sid and sid == self.featured and 'native' in session['sources']:
                        default = dict(choice, source='native')
                        if self.snapshot is not None:
                            featured = {'context': cid, 'session': sid}
                            default['edition'] = 'snapshot'
        self.library = dict(lib, defaultSelection=default, featured=featured, archiveName=self.root.name)
        self.catalog_time = monotonic()
        return self.library

    def _select(self, params):
        lib = self._library()
        if ('context' in params) != ('session' in params):
            raise RequestError(400, 'Select both context and session')
        default = lib['defaultSelection'] or {}
        cid = params.get('context', default.get('context'))
        sid = params.get('session', default.get('session'))
        pair = self.sessions.get((cid, sid))
        if pair is None:
            raise RequestError(404, 'Session not found')
        context, session = pair
        sources = session['sources']
        source = params.get('source', sources[0] if sources else '')
        if source not in session['recordings']:
            raise RequestError(404, 'Recording not found')
        has_snapshot = source == 'native' and lib['featured'] == {'context': cid, 'session': sid}
        edition = params.get('edition', 'snapshot' if has_snapshot else 'latest')
        if edition != 'latest' and (edition != 'snapshot' or not has_snapshot):
            raise RequestError(400, 'Unknown edition for this recording')
        return context, session, source, edition

    def _hook_children(self, cid, sid):
        # A source selector applies to the entire tree. An intermediate agent
        # can lack callbacks even when a deeper descendant captured its own.
        queue, seen = deque([(cid, sid)]), {cid}
        while queue:
            context_id, nearest = queue.popleft()
            for child in self.children.get(context_id, ()):
                child_id = child['id']
                if child_id in seen:
                    continue
                seen.add(child_id)
                session = next((s for s in child['sessions'] if child_id == 'codex-' + s['id']), None)
                parent = nearest
                if session and 'hook' in session['recordings']:
                    yield child_id, session['id'], session['recordings']['hook'], parent, session['title']
                    parent = session['id']
                queue.append((child_id, parent))

    def _cached_view(self, key, params, opening, stamp=None):
        version = params.get('view', self.recent.get(key))
        view = self.views.get((key, version))
        if 'view' in params and view is None:
            raise RequestError(409, 'View expired. Refresh the selected session.')
        if view is not None and opening and 'view' not in params and stamp != view.review_stamp:
            return None
        if view is not None and ('view' in params or key[3] == 'snapshot' or not opening
                                 or (params.get('refresh') != '1' and monotonic() - view.created < 10)):
            self.views.move_to_end((key, version))
            return view
        return None

    def _view(self, params, opening):
        # A complete versioned selection already identifies a frozen view.
        # Reading its events must not wait for an unrelated directory rescan.
        key = tuple(params.get(k) for k in _SELECTION)
        if 'view' in params and all(key):
            with self.cache:
                return self._cached_view(key, params, opening)
        with self.library_lock:
            context, session, source, edition = self._select(params)
            cid, sid = context['id'], session['id']
            key = cid, sid, source, edition
            use_tree = source == 'native' and (edition == 'snapshot' or cid in self.families)
            children = list(self._hook_children(cid, sid)) if source == 'hook' else []

        # Serialize builders only when they target the same session and source.
        stamp = review_stamp(self.root, sid) if opening and source == 'native' else None
        if opening and source == 'native' and edition == 'latest':
            stamp = (stamp, worker_review_stamp(self.root, sid), task_store.review_stamp(self.root, sid),
                     task_store.review_stamp(self.root, sid, stages=True))
        with self.cache:
            while True:
                view = self._cached_view(key, params, opening, stamp)
                if view is not None:
                    return view
                if key not in self.loading:
                    break
                self.cache.wait()
            self.loading.add(key)
        try:
            view = self._build_view(key, context, session, use_tree, children)
            view.review_stamp = stamp
            with self.cache:
                self.recent[key] = view.version
                self.views[key, view.version] = view
                if len(self.views) > 8:
                    (old_key, old_version), _ = self.views.popitem(last=False)
                    if self.recent.get(old_key) == old_version:
                        del self.recent[old_key]
            return view
        finally:
            with self.cache:
                self.loading.remove(key)
                self.cache.notify_all()

    def review_inputs(self, session_id, *, timeline=False):
        """Build a fresh native/latest projection without importing a previous review."""
        params = _selection(session_id)
        with self.library_lock:
            try:
                context, session, _, _ = self._select(params)
            except RequestError as exc:
                raise ValueError(str(exc)) from None
            use_tree = context['id'] in self.families
        model, index, _ = self._projection(tuple(params[k] for k in _SELECTION), context, session, use_tree, [],
                                           timeline=timeline)
        return model, index

    def _projection(self, key, context, session, use_tree, children, *, timeline=True):
        cid, sid, source, edition = key
        physical, title = session['recordings'][source], session['title']
        frozen = edition == 'snapshot'
        if use_tree:
            model, index = build_tree(self.root, self.home, sid, snapshot=self.snapshot if frozen else None)
            origins = {agent: ('codex-' + agent, agent) for agent in index}
            curated = _story(model, index, deepcopy(self.story)) if frozen and self.story else None
            model['story'] = describe_tree(self.root, model, index, title=title, curated=curated, timeline=timeline)
        else:
            if source == 'claude' and session.get('role') == 'main':
                children = [(cid, s['id'], s['recordings']['claude'], sid, s['title'])
                            for s in context['sessions'] if s.get('parentSession') == sid and 'claude' in s['sources']]
            model, index = build_detail(self.root, cid, sid, physical, source, title=title, children=children,
                                        timeline=timeline)
            if source == 'claude-recall':
                model['story']['subtitle'] = 'This view shows submitted prompts from the Claude Code input history.'
            origins = {child: (ctx, journal) for ctx, child, journal, _, _ in children}
            origins[sid] = (cid, physical)
        model.update(selection=dict(zip(_SELECTION, key)),
                     contextTitle=context['title'], sessionTitle=title, featuredTimeline=frozen and bool(self.story))
        return model, index, origins

    def _build_view(self, key, context, session, use_tree, children):
        model, index, origins = self._projection(key, context, session, use_tree, children)
        if key[2] == 'native':
            if key[3] == 'snapshot':
                if review_available(self.root, model['root']):
                    model['semanticAvailable'] = True
            else:
                review = load_review(self.root, model, index)
                if review is not None:
                    model['semantic'] = review
                workers = load_worker_reviews(self.root, model, index)
                if workers:
                    model['subagentReviews'] = workers
                tasks = task_store.load_review(self.root, model, index)
                if tasks is not None:
                    bind_task_events(model, tasks)
                    bind_stages(self.root, model, index, tasks)
                    model['taskReview'] = tasks
                if not context['parentContext'] and _UUID.fullmatch(model['root']):
                    from .review_session import review_action
                    model['reviewAction'] = review_action(self.root, model['root'], tasks)
        return SessionView(self.root, model, index, origins)

    def start_review(self, query, port):
        params = _query(query)
        sid = _review_target(params)
        with self.library_lock:
            context, _, _, _ = self._select(params)
            if context['parentContext']:
                raise RequestError(400, 'Select the parent session to review this subagent.')
        return _json(self.jobs.start(sid, port))

    def route(self, path, query):
        if path == '/api/review/status':
            return _json(self.jobs.status(_review_target(_query(query))))
        evidence = re.fullmatch(r'/api/evidence/([^/]{1,255})/([1-9][0-9]{0,9})', path)
        if not evidence and path not in ('/api/library', '/api/session', '/api/events', '/api/review'):
            return None
        params = _query(query)
        refresh = params.get('refresh') == '1'
        try:
            if path == '/api/review':
                if not params:
                    return _json(dict(archive=archive_digest(self.root)))
                with self.library_lock:
                    self._library(refresh=True)
                view = self._view(dict(params, refresh='1'), True)
                return _json(dict(review=view.review_digest))
            if path == '/api/library':
                with self.library_lock:
                    library = self._library(refresh)
                return _json(library)
            view = self._view(params, path == '/api/session')
            if path == '/api/session':
                return view.data
            if path == '/api/events':
                return _json(view.events(params))
            return _json(view.evidence(unquote(evidence[1]), int(evidence[2]), target_only=params.get('field') == 'target'))
        except (OSError, KeyError, ValueError, TypeError, OverflowError, RecursionError, sqlite3.Error):
            raise RequestError(409, 'The selected recording could not be read. Refresh to retry.') from None


def serve_library(records, home, featured=None, story_path=None, snapshot_path=None, port=8765):
    from .archive import featured_review

    def load(path):
        return json.loads(Path(path).expanduser().read_bytes()) if path else None
    if not any((featured, story_path, snapshot_path)):
        featured, story, snapshot = featured_review(Path(records))
    else:
        story, snapshot = load(story_path), load(snapshot_path)
    viewer = LibraryViewer(records, home, featured, story, snapshot)
    return run_server(http_handler(read_assets(), viewer.route, viewer.start_review), port)
