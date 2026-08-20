from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ElementSignals(BaseModel):
	"""Selector-relevant facts about the element the agent acted on."""

	model_config = ConfigDict(extra='forbid')

	tag_name: str
	attributes: dict[str, str] = Field(default_factory=dict)
	xpath: str = ''
	ax_role: str | None = None
	ax_name: str | None = None
	text: str | None = None


class LocatorCandidate(BaseModel):
	"""A Playwright locator expression, minus the `page.` prefix."""

	model_config = ConfigDict(extra='forbid')

	expr: str
	kind: str
	score: int
	probe_css: str | None = None
	match_count: int | None = None
	position: int | None = None


class RecordedAction(BaseModel):
	"""One successful action, with selectors already proven against the page."""

	model_config = ConfigDict(extra='forbid')

	step: int
	action: str
	params: dict[str, Any] = Field(default_factory=dict)
	intent: str | None = None
	url: str = ''
	element: ElementSignals | None = None
	verified: list[str] = Field(default_factory=list)
	unverified: list[str] = Field(default_factory=list)
	duration_ms: int = 0
