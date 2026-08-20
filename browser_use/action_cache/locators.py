"""Locator synthesis and in-page verification for cached actions."""

# Note(aryanshridhar): Most of the lines here is copied directly from optexity/inference/core/interaction/utils.py
# TODO(aryanshridhar): Find a better method to handle this. Maybe make optexity import from browser use.

import logging
import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from browser_use.action_cache.views import ElementSignals, LocatorCandidate

if TYPE_CHECKING:
	from browser_use.browser.session import BrowserSession

logger = logging.getLogger(__name__)

_DYNAMIC_PREFIX_RE = re.compile(
	r'^(?::r[0-9a-z]*:?$|react-|ember\d|radix-|headlessui-|jss\d|sc-|css-[a-z0-9]+$|emotion-)',
	re.IGNORECASE,
)
_UUID_RE = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', re.IGNORECASE)

_VERIFY_JS = """
function(selectors) {
	const results = [];
	for (const selector of selectors) {
		try {
			const matches = Array.from(document.querySelectorAll(selector));
			results.push({ count: matches.length, position: matches.indexOf(this) });
		} catch (err) {
			results.push({ count: -1, position: -1 });
		}
	}
	return results;
}
"""


def _quote_locator_value(value: str, max_len: int = 120) -> str:
	collapsed = ' '.join(value.split())
	escaped = collapsed.replace('\\', '\\\\').replace('"', '\\"')
	if len(escaped) > max_len:
		escaped = escaped[: max_len - 3] + '...'
	return f'"{escaped}"'


def _short_element_text(element: Any) -> str:
	ax = getattr(element, 'ax_node', None)
	text = (ax.name or '').strip() if ax and ax.name else ''
	if not text:
		getter = getattr(element, 'get_meaningful_text_for_llm', None)
		if callable(getter):
			try:
				text = (getter() or '').strip()
			except Exception:
				text = ''
	text = ' '.join(text.split())
	return text if 0 < len(text) <= 60 else ''


def _looks_dynamic(value: str) -> bool:
	if not value:
		return True
	v = value.strip()
	if _UUID_RE.search(v) or _DYNAMIC_PREFIX_RE.match(v):
		return True
	if re.search(r'\d{4,}', v):
		return True
	for seg in re.split(r'[\s_\-]+', v):
		if len(seg) < 5:
			continue
		digits = sum(c.isdigit() for c in seg)
		has_alpha = any(c.isalpha() for c in seg)
		vowels = sum(c in 'aeiouAEIOU' for c in seg)
		if has_alpha and digits >= 2:
			return True
		if has_alpha and vowels == 0 and len(seg) >= 6:
			return True
	return False


def _escape_css_attr_value(value: str) -> str:
	"""Escape a value for safe interpolation inside a CSS attribute selector, e.g. [attr='...'].

	Without this, a value containing a single quote (e.g. data-testid="user's-name")
	produces syntactically invalid CSS. That breaks the probe (querySelectorAll throws,
	so the candidate gets count=-1/position=-1) *and* the final Playwright selector that
	would eventually be replayed. Since a probe_css of -1/-1 doesn't satisfy either the
	"verified" branch or the "probe_css is None" unverified branch in verify(), the
	candidate previously vanished from both output lists silently.
	"""
	return value.replace('\\', '\\\\').replace("'", "\\'")


def _css_attr(tag: str, attr: str, value: str) -> str:
	return f"{tag}[{attr}='{_escape_css_attr_value(value)}']"


_TEST_HOOK_ATTRIBUTES = ('data-testid', 'data-test-id', 'data-test', 'data-cy', 'data-qa')
_SKIP_UNIQUE_ATTRS = frozenset(
	{
		*_TEST_HOOK_ATTRIBUTES,
		'id',
		'name',
		'class',
		'style',
		'href',
		'src',
		'value',
		'type',
		'placeholder',
		'aria-label',
		'role',
	}
)


def scored_candidates_for_element(element: Any) -> list[tuple[int, str, str]]:
	"""Rank Playwright locator expressions for a DOM node."""
	quote = _quote_locator_value
	attrs = getattr(element, 'attributes', None) or {}
	tag = (getattr(element, 'tag_name', '') or '*').lower()
	text = _short_element_text(element)
	ax = getattr(element, 'ax_node', None)
	role = (ax.role or '').strip() if ax and ax.role else ''
	name = (ax.name or '').strip() if ax and ax.name else ''

	candidates: list[tuple[int, str, str]] = []

	for attr in _TEST_HOOK_ATTRIBUTES:
		val = (attrs.get(attr) or '').strip()
		if val and not _looks_dynamic(val):
			if attr == 'data-testid':
				candidates.append((100, 'test-id', f'get_by_test_id({quote(val)})'))
			else:
				candidates.append((98, 'test-id', f'locator({quote(_css_attr(tag, attr, val), 400)})'))

	el_id = (attrs.get('id') or '').strip()
	if el_id and not _looks_dynamic(el_id):
		if re.match(r'^[A-Za-z][\w-]*$', el_id):
			id_sel = f'#{el_id}'
		else:
			id_sel = _css_attr(tag, 'id', el_id)
		candidates.append((92, 'id', f'locator({quote(id_sel, 400)})'))

	# Unique data-* hooks the test-id list does not cover, e.g. data-livewire-download.
	for attr, raw in attrs.items():
		val = (raw or '').strip() if isinstance(raw, str) else ''
		if not attr.startswith('data-') or attr in _SKIP_UNIQUE_ATTRS or not val or _looks_dynamic(val):
			continue
		candidates.append((90, 'data-attr', f'locator({quote(_css_attr(tag, attr, val), 400)})'))

	nm = (attrs.get('name') or '').strip()
	if nm and not _looks_dynamic(nm):
		candidates.append((84, 'name', f'locator({quote(_css_attr(tag, "name", nm), 400)})'))

	aria_label = (attrs.get('aria-label') or '').strip()
	if aria_label and not _looks_dynamic(aria_label):
		candidates.append((76, 'aria-label', f'get_by_label({quote(aria_label)})'))

	if role and name and not _looks_dynamic(name):
		candidates.append((72, 'role+name', f'get_by_role({quote(role)}, name={quote(name)})'))

	placeholder = (attrs.get('placeholder') or '').strip()
	if placeholder and not _looks_dynamic(placeholder):
		candidates.append((64, 'placeholder', f'get_by_placeholder({quote(placeholder)})'))

	stable_classes = [c for c in (attrs.get('class') or '').split() if c and not _looks_dynamic(c)]
	if stable_classes:
		sel = tag + ''.join(f'.{c}' for c in stable_classes[:3])
		score = 50 + min(len(stable_classes), 3) * 3
		if text:
			candidates.append((score + 6, 'css+text', f'locator({quote(sel, 400)}, has_text={quote(text)})'))
		else:
			candidates.append((score, 'css', f'locator({quote(sel, 400)})'))

	if text:
		if role:
			candidates.append((40, 'role+text', f'get_by_role({quote(role)}, name={quote(text)})'))
		else:
			candidates.append((38, 'text', f'get_by_text({quote(text)})'))

	xpath = (getattr(element, 'xpath', '') or '').strip()
	if xpath:
		candidates.append((10, 'xpath', f'locator({quote("xpath=" + xpath, 400)})'))

	candidates.sort(key=lambda c: c[0], reverse=True)
	return candidates


def _probe_css(expr: str) -> str | None:
	"""CSS selector we can check with querySelectorAll.

	``has_text=`` is Playwright-only, but the CSS argument can still be probed.
	If that CSS already matches many nodes, the has_text locator is not unique either.

	Note: the returned probe selector deliberately covers only the raw CSS portion of
	a ``css+text`` expression, not the ``has_text`` filter. See the comment in verify()
	for why the resulting position/count are only trusted for the "already unique"
	case and never used to synthesize a ``.nth()`` index for these candidates.
	"""
	if not expr.startswith('locator("'):
		return None
	rest = expr[len('locator("') :]
	end = rest.find('"')
	if end == -1:
		return None
	inner = rest[:end]
	if not inner or inner.startswith('xpath='):
		return None
	return inner


def signals_from_node(node: Any) -> ElementSignals:
	ax_node = getattr(node, 'ax_node', None)
	text = ''
	text_getter = getattr(node, 'get_meaningful_text_for_llm', None)
	if callable(text_getter):
		try:
			text = text_getter() or ''
		except Exception:
			text = ''
	return ElementSignals(
		tag_name=(getattr(node, 'tag_name', '') or '*').lower(),
		attributes=getattr(node, 'attributes', None) or {},
		xpath=(getattr(node, 'xpath', '') or '').strip(),
		ax_role=(ax_node.role or None) if ax_node else None,
		ax_name=(ax_node.name or None) if ax_node else None,
		text=text or None,
	)


def scored_candidates(signals: ElementSignals) -> list[LocatorCandidate]:
	element = SimpleNamespace(
		tag_name=signals.tag_name,
		attributes=signals.attributes,
		xpath=signals.xpath,
		ax_node=SimpleNamespace(role=signals.ax_role, name=signals.ax_name) if (signals.ax_role or signals.ax_name) else None,
		get_meaningful_text_for_llm=lambda t=signals.text or '': t,
	)
	return [
		LocatorCandidate(expr=expr, kind=kind, score=score, probe_css=_probe_css(expr))
		for score, kind, expr in scored_candidates_for_element(element)
	]


async def verify(
	candidates: list[LocatorCandidate],
	node: Any,
	browser_session: 'BrowserSession',
) -> tuple[list[str], list[str]]:
	"""Ask the live page which CSS candidates resolve to exactly this element."""
	probeable = [candidate for candidate in candidates if candidate.probe_css]
	if probeable:
		cdp_session = await browser_session.cdp_client_for_node(node)
		resolved = await cdp_session.cdp_client.send.DOM.resolveNode(
			params={'backendNodeId': node.backend_node_id},
			session_id=cdp_session.session_id,
		)
		object_id = resolved['object']['objectId']
		response = await cdp_session.cdp_client.send.Runtime.callFunctionOn(
			params={
				'objectId': object_id,
				'functionDeclaration': _VERIFY_JS,
				'arguments': [{'value': [candidate.probe_css for candidate in probeable]}],
				'returnByValue': True,
			},
			session_id=cdp_session.session_id,
		)
		for candidate, outcome in zip(probeable, response['result']['value']):
			candidate.match_count = outcome['count']
			candidate.position = outcome['position']

	verified: list[tuple[int, str]] = []
	unverified: list[tuple[int, str]] = []
	for candidate in candidates:
		if candidate.probe_css is None:
			unverified.append((candidate.score, candidate.expr))
		elif candidate.position == 0 and candidate.match_count == 1:
			verified.append((candidate.score, candidate.expr))
		elif candidate.position is not None and candidate.position >= 0 and (candidate.match_count or 0) > 1:
			if 'has_text=' in candidate.expr:
				unverified.append((candidate.score, candidate.expr))
			else:
				verified.append((candidate.score - 25, f'{candidate.expr}.nth({candidate.position})'))

	verified.sort(key=lambda scored: scored[0], reverse=True)
	unverified.sort(key=lambda scored: scored[0], reverse=True)
	return [expr for _, expr in verified], [expr for _, expr in unverified]