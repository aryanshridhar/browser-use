"""Tests for action_cache locator synthesis and CDP identity verification.

Usage:
    uv run pytest -vxs tests/ci/test_action_cache.py
"""

import json

import pytest
from pytest_httpserver import HTTPServer

from browser_use.action_cache import LocatorCandidate, scored_candidates, signals_from_node, verify
from browser_use.browser import BrowserSession
from browser_use.browser.events import NavigateToUrlEvent
from browser_use.browser.profile import BrowserProfile
from browser_use.dom.views import EnhancedDOMTreeNode
from tests.ci.conftest import create_mock_llm

TEST_PAGE = """
<!DOCTYPE html>
<html><body>
	<form id="signup">
		<input name="01___email" class="inp" type="text">
		<input class="inp" type="text">
		<input class="inp" type="text">
		<button id="decoy">Decoy</button>
	</form>
	<button type="button" class="btn btn-primary btn-download-with-progress" data-livewire-download="document">Create file</button>
	<button type="button" class="btn btn-primary btn-download-with-progress" data-livewire-download="image">Create file</button>
	<button type="button" class="btn btn-primary btn-download-with-progress" data-livewire-download="video">Create file</button>
</body></html>
"""


@pytest.fixture(scope='module')
def base_url():
	server = HTTPServer()
	server.start()
	server.expect_request('/form').respond_with_data(TEST_PAGE, content_type='text/html')
	yield f'http://{server.host}:{server.port}'
	server.stop()


@pytest.fixture(scope='module')
async def browser_session():
	session = BrowserSession(browser_profile=BrowserProfile(headless=True, user_data_dir=None, keep_alive=True))
	await session.start()
	yield session
	await session.kill()
	await session.event_bus.stop(clear=True, timeout=5)


@pytest.fixture(scope='module')
async def selector_map(browser_session, base_url):
	await browser_session.event_bus.dispatch(NavigateToUrlEvent(url=f'{base_url}/form'))
	state = await browser_session.get_browser_state_summary(include_screenshot=False, include_recent_events=False)
	assert state.dom_state is not None
	return state.dom_state.selector_map


def _find(selector_map, predicate) -> EnhancedDOMTreeNode:
	for node in selector_map.values():
		if predicate(node.attributes or {}):
			return node
	raise AssertionError('no matching element in selector map')


def test_dynamic_class_is_dropped_but_semantic_one_is_kept():
	signals = signals_from_node(SimpleNamespaceNode(tag_name='input', attributes={'class': 'inp css-1x2y3z', 'name': 'email'}))
	class_exprs = [c.expr for c in scored_candidates(signals) if c.kind == 'css']
	assert class_exprs == ['locator("input.inp")']


def test_unique_data_attr_outranks_shared_class_and_text():
	"""Eight 'Create file' buttons share class+text; data-livewire-download is unique."""
	from types import SimpleNamespace

	node = SimpleNamespaceNode(
		tag_name='button',
		attributes={
			'type': 'button',
			'class': 'btn btn-primary btn-download-with-progress',
			'data-livewire-download': 'image',
		},
	)
	node.ax_node = SimpleNamespace(role='button', name='Create file')
	candidates = scored_candidates(signals_from_node(node))
	assert candidates[0].expr == "locator(\"button[data-livewire-download='image']\")"
	has_text = [c for c in candidates if 'has_text=' in c.expr]
	assert has_text
	assert has_text[0].probe_css == 'button.btn.btn-primary.btn-download-with-progress'


async def test_unique_data_attr_is_verified_over_shared_class_text(selector_map, browser_session):
	node = _find(selector_map, lambda attrs: attrs.get('data-livewire-download') == 'image')
	verified, _unverified = await verify(scored_candidates(signals_from_node(node)), node, browser_session)
	assert verified, 'expected a unique locator to survive page verification'
	assert verified[0] == "locator(\"button[data-livewire-download='image']\")"
	assert not any('has_text=' in expr and '.nth(' not in expr for expr in verified)


async def test_named_input_gets_a_verified_name_selector(selector_map, browser_session):
	node = _find(selector_map, lambda attrs: attrs.get('name') == '01___email')
	verified, _unverified = await verify(scored_candidates(signals_from_node(node)), node, browser_session)
	assert 'locator("input[name=\'01___email\']")' in verified


async def test_ambiguous_element_is_disambiguated_by_index(selector_map, browser_session):
	node = _find(selector_map, lambda attrs: attrs.get('class') == 'inp' and 'name' not in attrs)
	verified, _unverified = await verify(scored_candidates(signals_from_node(node)), node, browser_session)
	assert verified, 'expected at least one indexed locator'
	assert all('.nth(' in expr for expr in verified), verified


async def test_selector_matching_a_different_element_is_rejected(selector_map, browser_session):
	node = _find(selector_map, lambda attrs: attrs.get('name') == '01___email')
	decoy = LocatorCandidate(expr='locator("#decoy")', kind='id', score=92, probe_css='#decoy')
	verified, unverified = await verify([decoy], node, browser_session)
	assert verified == []
	assert unverified == []


async def test_multi_act_hook_writes_a_replayable_trace(selector_map, browser_session, tmp_path):
	from browser_use.action_cache import ActionCache
	from browser_use.agent.service import Agent

	trace_path = tmp_path / 'trace.jsonl'
	agent = Agent(task='fill in the email', llm=create_mock_llm(), browser_session=browser_session)
	agent._action_cache = ActionCache(trace_path)
	email = _find(selector_map, lambda attrs: attrs.get('name') == '01___email')
	index = next(i for i, node in selector_map.items() if node.backend_node_id == email.backend_node_id)

	ActionModel = agent.ActionModel
	await agent.multi_act([ActionModel(input={'index': index, 'text': 'Ada'})], cache=True)
	await agent.multi_act([ActionModel(wait={'seconds': 0})], cache=True)

	assert len(agent._action_cache.records) == 1, 'wait has no InteractionAction equivalent and must not be recorded'
	record = agent._action_cache.records[0]
	assert record.action == 'input'
	assert record.params == {'text': 'Ada'}, 'the stale element index must not be carried forward'
	assert 'locator("input[name=\'01___email\']")' in record.verified
	assert json.loads(trace_path.read_text().splitlines()[0])['action'] == 'input'


def test_action_cache_initializes_trace_file(tmp_path):
	from browser_use.action_cache import ActionCache

	active = ActionCache(tmp_path / 'trace.jsonl')
	assert active.path == tmp_path / 'trace.jsonl'
	assert active.records == []


class SimpleNamespaceNode:
	"""Minimal duck-typed node shape for locator synthesis tests."""

	def __init__(self, tag_name: str, attributes: dict[str, str], parent_node=None):
		self.tag_name = tag_name
		self.attributes = attributes
		self.parent_node = parent_node
		self.xpath = ''
		self.ax_node = None
		self.node_type = 1
		self.shadow_root_type = None
