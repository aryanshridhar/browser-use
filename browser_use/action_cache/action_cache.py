"""Locator-based cache: capture selectors before the action, keep successful ones."""

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from browser_use.action_cache.generic import ActionCacheGeneric
from browser_use.action_cache.locators import scored_candidates, signals_from_node, verify
from browser_use.action_cache.views import RecordedAction

if TYPE_CHECKING:
	from browser_use.browser.session import BrowserSession
	from browser_use.dom.views import EnhancedDOMTreeNode

logger = logging.getLogger(__name__)

# Only actions that map onto a concrete browser interaction. Everything else the agent
# can do - screenshot, extract, evaluate, dropdown_options, find_text, done, the file
# tools - has no representation in a replayable schema, so caching it would only produce
# a trace that cannot be compiled.
RECORDABLE: dict[str, str] = {
	'click': 'click_element',
	'input': 'input_text',
	'select_dropdown': 'select_option',
	'upload_file': 'upload_file',
	'navigate': 'go_to_url',
	'go_back': 'go_back',
	'send_keys': 'key_press',
	'switch': 'switch_tab',
	'close': 'close_current_tab',
	'scroll': 'scroll',
}

# The element is addressed by `index` on the way in and by a locator on the way out, so
# carrying the index forward would just invite someone to replay a stale one.
_DROPPED_PARAMS = frozenset({'index'})

TRACE_FILENAME = 'trace.jsonl'


class ActionCache(ActionCacheGeneric):
	"""In-memory record of successful actions, with an optional JSONL dump for debugging."""

	def __init__(self, path: Path | None = None) -> None:
		self.path = path
		self.records: list[RecordedAction] = []
		self._step = 0
		if path is not None:
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text('', encoding='utf-8')
			logger.info(f'action_cache: caching actions to {path}')

	async def begin(
		self,
		action_name: str,
		params: dict[str, Any],
		node: 'EnhancedDOMTreeNode | None',
		browser_session: 'BrowserSession',
		intent: str | None,
	) -> RecordedAction | None:
		if action_name not in RECORDABLE:
			return None
		try:
			signals = None
			verified: list[str] = []
			unverified: list[str] = []
			if node is not None:
				signals = signals_from_node(node)
				verified, unverified = await verify(scored_candidates(signals), node, browser_session)
				if not verified:
					logger.debug(f'action_cache: no verified locator for <{signals.tag_name}>, falling back to {unverified[:1]}')
			self._step += 1
			return RecordedAction(
				step=self._step,
				action=action_name,
				params={key: value for key, value in params.items() if key not in _DROPPED_PARAMS},
				intent=intent,
				url=await browser_session.get_current_page_url(),
				element=signals,
				verified=verified,
				unverified=unverified,
			)
		except Exception as e:
			logger.warning(f'action_cache: could not cache {action_name}: {type(e).__name__}: {e}')
			return None

	def end(self, record: RecordedAction, error: str | None, duration_ms: int) -> None:
		if error:
			logger.debug(f'action_cache: dropping failed {record.action}: {error[:120]}')
			return
		record.duration_ms = duration_ms
		self.records.append(record)
		if self.path is None:
			return
		try:
			with self.path.open('a', encoding='utf-8') as trace_file:
				trace_file.write(record.model_dump_json(exclude_none=True) + '\n')
		except OSError as e:
			logger.warning(f'action_cache: could not write {self.path}: {e}')
