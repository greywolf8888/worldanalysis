import pytest
from unittest.mock import patch

from transfer_requests import (DECISIONS, RECEIPTS, REQUESTS, TASKS, current_account_selection,
                               payload, publish_record)


@pytest.fixture
def old_and_new_account(tmp_path):
    request_id = 'transfer-' + 'a' * 40
    session = 'session-10000000-0000-4000-8000-000000000001'
    target = '/apps/approved/private'
    old = {'browserSession': 'browser:10000000-0000-4000-8000-000000000002',
           'accountTab': 'tab:10000000-0000-4000-8000-000000000003',
           'panTab': 'tab:10000000-0000-4000-8000-000000000004'}
    current = {'browserSession': 'browser:20000000-0000-4000-8000-000000000002',
               'accountTab': 'tab:20000000-0000-4000-8000-000000000003',
               'panTab': 'tab:20000000-0000-4000-8000-000000000004'}
    request = {'record_id': request_id, 'receive_target': target,
               'items': [{'resource_version_id': f'version-{rank}'} for rank in (1, 2, 3)]}
    request_ref = publish_record(tmp_path, REQUESTS, request_id, request)
    original_scope = request_id + '-scope'
    old_task_ref = publish_record(tmp_path, TASKS, original_scope, {'task_id': original_scope})
    old_receipt_ref = publish_record(tmp_path, RECEIPTS, original_scope, {'task_id': original_scope,
        'task_sha256': old_task_ref['sha256'], 'producer': 'dsh', 'record_type': 'dsh_receipt', 'session_id': session,
        'execution_allowed': False, 'result': {'dedicated_transfer_readback': {'browser_binding': old,
            'transfer_request_ref': request_ref, 'account_logged_in': True, 'target_readback_verified': True,
            'target': target, 'cloud_submissions': 0}}})
    choice_id = request_id + '-current-account'
    choice = {'schema_version': 1, 'record_type': 'user_current_dsh_account', 'record_id': choice_id,
              'producer': 'codex-control', 'request_ref': request_ref, 'confirmation_channel': 'codex_direct_user_choice',
              'confirmation_actor': 'user', 'execution_allowed': False, 'origin': 'https://pan.baidu.com',
              'user_message_reference': 'call_' + 'a' * 32, 'confirmed_at': '2026-01-01T00:00:00Z',
              'desktop_session_id': session, 'browser_session': old['browserSession'], 'account_tab': old['accountTab'],
              'official_receipt_ref': old_receipt_ref, 'scope_ref': old_task_ref, 'target': target}
    choice_ref = publish_record(tmp_path, DECISIONS, choice_id, choice)
    return tmp_path, request_ref, old_receipt_ref, choice_ref, choice, current


def exercise_rebind(fixture, rank, update=None):
    root, request_ref, old_receipt_ref, choice_ref, choice, current = fixture
    request_id = choice['request_ref']['path'].split('/')[-1][:-5]
    session, target = choice['desktop_session_id'], choice['target']
    scope_id = request_id + '-scope-' + str(rank) * 24
    previous = {'path': f'_exchange/codex/ranked-deliveries/{request_id}-rank-{rank - 1}.json', 'sha256': 'd' * 64}
    scope = {'inputs': {'acquisition_scope': 'project_folder', 'transfer_request_ref': request_ref, 'item_rank': rank,
                        'current_account_ref': choice_ref, 'previous_delivery_ref': previous}}
    scope_ref = publish_record(root, TASKS, scope_id, scope)
    proof = {'transfer_request_ref': request_ref, 'browser_binding': current, 'acquisition_scope': 'project_folder',
             'current_account_ref': choice_ref, 'account_logged_in': True, 'account_matches': True, 'target': target,
             'target_readback_verified': True, 'current_official_challenge_visible': False, 'cloud_submissions': 0,
             'account_rebind': {'evidence_class': 'normal_official_private_target_readback',
                'original_browser_session': choice['browser_session'], 'previous_delivery_ref': previous, 'target': target,
                'verified_previous_target_root_id': '1234', 'direct_parent_only': True, 'same_official_account_context': True}}
    if update:
        update(proof)
    receipt_ref = publish_record(root, RECEIPTS, scope_id, {'task_id': scope_id, 'session_id': session,
        'task_sha256': scope_ref['sha256'], 'record_type': 'dsh_receipt', 'producer': 'dsh', 'execution_allowed': False,
        'result': {'dedicated_transfer_readback': proof}})
    previous_plan = {'path': '_exchange/dsh/plans/previous.json', 'sha256': 'a' * 64}
    previous_task = {'path': '_exchange/control/tasks/previous.json', 'sha256': 'b' * 64}
    previous_version = f'version-{rank - 1}'
    auth_ref = publish_record(root, '_exchange/control/download-authorizations/', 'download-prior', {
        'record_type': 'user_confirmation', 'producer': 'codex-control', 'confirmation_actor': 'user',
        'execution_allowed': True, 'client_account_ref': choice_ref, 'acquisition_scope': 'project_folder',
        'authorized_task_id': 'download-prior', 'download_provider': 'baidu_windows_client',
        'transfer_plan_ref': previous_plan, 'transfer_task_ref': previous_task,
        'download_readback_scope': {'target': target, 'target_root_id': '1234', 'client_account_ref': choice_ref,
           'resource_version_id': previous_version, 'transfer_task_ref': previous_task}})
    download_ref = publish_record(root, '_exchange/dsh/download-receipts/', 'download-prior-000001', {
        'record_type': 'dsh_download_receipt', 'producer': 'dsh', 'authorization_ref': auth_ref, 'session_id': session,
        'task_id': 'download-prior', 'provider': 'baidu_windows_client', 'client_transfer': {
            'account_ref': choice_ref, 'target_root_id': '1234', 'state': 'complete', 'all_children_completed': True}})
    intake_ref = publish_record(root, '_exchange/codex/intake/', 'previous-queue', {'download_complete': True,
        'download_authorization_ref': auth_ref, 'download_receipt_ref': download_ref, 'resource_version_id': previous_version})

    def deliver(workspace, reference, previous_rank, delivered_ref):
        assert (workspace, reference, previous_rank, delivered_ref) == (root, request_ref, rank - 1, previous)
        return {'intake_ref': intake_ref, 'plan_ref': previous_plan}

    with patch('transfer_requests.current_scope', return_value=(scope_id, scope, scope_ref)) as linked, \
            patch('transfer_requests.scope_dispatch', return_value=('notification_accepted', session)), \
            patch('transfer_requests.delivery_helper', return_value={'validate_ranked_delivery': deliver}):
        assert current_account_selection(root, choice_ref, request_ref, session=session)['receiptRef'] == old_receipt_ref
        result = current_account_selection(root, choice_ref, request_ref, current, session, readback_ref=receipt_ref)
        linked.assert_called_once_with(root, request_id, request_ref, stop_at_scope_id=scope_id)
    assert result == {'browserSession': current['browserSession'], 'accountTab': current['accountTab'], 'target': target,
                      'selectionRef': choice_ref, 'receiptRef': receipt_ref}
    assert (root / choice_ref['path']).read_bytes() == payload(choice)


@pytest.mark.parametrize('rank', [2, 3])
def test_rebind_keeps_original_choice_and_uses_real_prior_private_root(old_and_new_account, rank):
    exercise_rebind(old_and_new_account, rank)


@pytest.mark.parametrize('change', [
    lambda proof: proof.update(current_official_challenge_visible=True),
    lambda proof: proof['account_rebind'].update(verified_previous_target_root_id='9999'),
    lambda proof: proof['account_rebind'].update(same_official_account_context=False),
    lambda proof: proof['account_rebind'].update(direct_parent_only=False),
])
def test_rebind_refuses_a_different_account_object_or_live_challenge(old_and_new_account, change):
    with pytest.raises(ValueError):
        exercise_rebind(old_and_new_account, 2, change)
