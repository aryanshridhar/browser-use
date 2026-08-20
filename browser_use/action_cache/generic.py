"""Generic action-cache strategy. Concrete caches implement begin/end."""

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

from browser_use.action_cache.views import RecordedAction

if TYPE_CHECKING:
	from browser_use.browser.session import BrowserSession
	from browser_use.dom.views import EnhancedDOMTreeNode


class ActionCacheGeneric(ABC):
	"""Capture successful LLM-driven actions so a run can be replayed later."""

	records: list[RecordedAction]

	@abstractmethod
	async def begin(
		self,
		action_name: str,
		params: dict[str, Any],
		node: 'EnhancedDOMTreeNode | None',
		browser_session: 'BrowserSession',
		intent: str | None,
	) -> RecordedAction | None:
		"""Snapshot the action before it runs. Return None to skip caching it."""

	@abstractmethod
	def end(self, record: RecordedAction, error: str | None, duration_ms: int) -> None:
		"""Commit the action if it succeeded."""
