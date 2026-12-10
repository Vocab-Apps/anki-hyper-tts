"""Offline discovery, failure cooldown, and configuration recovery tests."""
import copy
import unittest
from unittest.mock import Mock, patch

import cachetools
import requests

from hypertts_addon import config_models, constants, errors, languages, servicemanager, voice
from hypertts_addon.services import service_elevenlabscustom


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now


def response(data):
    result = Mock()
    result.json.return_value = data
    return result


def models():
    return [{'model_id': 'test-model', 'name': 'Eleven Test',
             'can_do_text_to_speech': True, 'languages': [{'language_id': 'en'}]}]


def inventory(voice_id='test-voice'):
    return {'voices': [{'voice_id': voice_id, 'name': 'Test', 'labels': {'gender': 'female'}}]}


class TestElevenLabsCustomDiscovery(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        # Deterministic expiry, including caches replaced by configure().
        ttl_cache = cachetools.TTLCache
        cache_factory = patch.object(service_elevenlabscustom.cachetools, 'TTLCache',
                                     side_effect=lambda maxsize, ttl: ttl_cache(maxsize, ttl, timer=self.clock))
        cache_factory.start()
        self.addCleanup(cache_factory.stop)
        self.service = service_elevenlabscustom.ElevenLabsCustom()
        self.service.configure({'api_key': 'test-key'})

    def test_success_is_cached_until_service_ttl(self):
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory()),
                response(models()), response(inventory('new-voice'))]) as get:
            original = self.service.voice_list()
            self.assertEqual(self.service.voice_list(), original)
            self.assertEqual(get.call_count, 2)
            self.clock.now = 601
            refreshed = self.service.voice_list()
            self.assertEqual(refreshed[0].voice_key['voice_id'], 'new-voice')
            self.assertEqual(get.call_count, 4)

    def test_successful_empty_discovery_is_cached_as_success(self):
        for model_data, voice_data in [(models(), {'voices': []}), ([], inventory())]:
            with self.subTest(models=model_data, voices=voice_data):
                self.service.configure({'api_key': 'test-key'})
                with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                        response(model_data), response(voice_data)]) as get:
                    self.assertEqual(self.service.voice_list(), [])
                    self.assertEqual(self.service.voice_list(), [])
                    self.assertEqual(get.call_count, 2)

    def test_transient_failure_cooldown_then_recovery(self):
        for endpoint in ['models', 'voices']:
            with self.subTest(endpoint=endpoint):
                self.service.configure({'api_key': 'test-key'})
                calls = [requests.exceptions.Timeout('private-exception-text')]
                if endpoint == 'voices':
                    calls.insert(0, response(models()))
                calls += [response(models()), response(inventory())]
                with patch.object(service_elevenlabscustom.requests, 'get', side_effect=calls) as get:
                    with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                        self.service.voice_list()
                    first_count = get.call_count
                    with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                        self.service.voice_list()
                    self.assertEqual(get.call_count, first_count)
                    self.clock.now += 31
                    self.assertEqual(len(self.service.voice_list()), 1)
                    self.assertEqual(get.call_count, first_count + 2)

    def test_http_failures_are_actionable_sanitized_and_rate_limited(self):
        for status in [400, 401, 403, 429, 500]:
            for endpoint in ['models', 'voices']:
                with self.subTest(status=status, endpoint=endpoint):
                    self.service.configure({'api_key': 'test-key'})
                    failed_response = Mock(status_code=status, text='private-response-text')
                    failure = requests.exceptions.HTTPError('private-exception-text', response=failed_response)
                    calls = [failure] if endpoint == 'models' else [response(models()), failure]
                    with patch.object(service_elevenlabscustom.requests, 'get', side_effect=calls) as get:
                        with self.assertLogs(service_elevenlabscustom.logger, level='WARNING') as logs:
                            with self.assertRaises(errors.ServiceVoiceDiscoveryError) as caught:
                                self.service.voice_list()
                        self.assertIn(str(status), str(caught.exception))
                        if status in (400, 401, 403):
                            self.assertIn('Services Configuration', str(caught.exception))
                        first_count = get.call_count
                        with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                            self.service.voice_list()
                        self.assertEqual(get.call_count, first_count)
                        for text in [str(caught.exception)] + logs.output:
                            self.assertNotIn('private-', text)
                            self.assertNotIn('test-key', text)

    def test_invalid_header_and_connection_errors_do_not_leak_raw_messages(self):
        for failure in [requests.exceptions.InvalidHeader('private-header-value'),
                        requests.exceptions.ConnectionError('private-connection-value')]:
            with self.subTest(failure=type(failure).__name__):
                self.service.configure({'api_key': 'test-key'})
                with patch.object(service_elevenlabscustom.requests, 'get', side_effect=failure):
                    with self.assertRaises(errors.ServiceVoiceDiscoveryError) as caught:
                        self.service.voice_list()
                    self.assertNotIn('private-', str(caught.exception))

    def test_unexpected_response_is_not_cached_as_a_successful_empty_list(self):
        malformed = [
            [response({})], [response([None])], [response([{'model_id': 'missing-capability'}])],
            [response([dict(models()[0], model_id=None)])],
            [response(models()), response({})],
            [response(models()), response({'voices': None})],
            [response(models()), response({'voices': [None]})],
            [response(models()), response({'voices': [{'voice_id': 'missing-name'}]})],
            [response(models()), response({'voices': [dict(inventory()['voices'][0], labels=None)]})],
            [response(models()), response({'voices': [dict(inventory()['voices'][0], labels={'gender': 'unknown'})]})],
        ]
        invalid_json = Mock()
        invalid_json.json.side_effect = ValueError('private-json-content')
        malformed.append([invalid_json])
        for calls in malformed:
            with self.subTest(calls=len(calls)):
                self.service.configure({'api_key': 'test-key'})
                with patch.object(service_elevenlabscustom.requests, 'get', side_effect=calls) as get:
                    with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                        self.service.voice_list()
                    first_count = get.call_count
                    with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                        self.service.voice_list()
                    self.assertEqual(get.call_count, first_count)
                self.service.configure({'api_key': 'corrected-key'})
                with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                        response(models()), response(inventory())]):
                    self.assertEqual(len(self.service.voice_list()), 1)

    def test_configure_immediately_clears_success_and_failure_caches(self):
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory('account-a'))]):
            self.assertEqual(self.service.voice_list()[0].voice_key['voice_id'], 'account-a')
        self.service.configure({'api_key': 'account-b-key'})
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=requests.exceptions.Timeout()):
            with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                self.service.voice_list()
        self.service.configure({'api_key': 'corrected-account-b-key'})
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory('account-b'))]) as get:
            self.assertEqual(self.service.voice_list()[0].voice_key['voice_id'], 'account-b')
            self.assertEqual(get.call_args.kwargs['headers']['xi-api-key'], 'corrected-account-b-key')

    def test_failed_refresh_does_not_return_last_successful_inventory(self):
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory())]):
            self.service.voice_list()
        self.clock.now = 601
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=requests.exceptions.Timeout()):
            with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                self.service.voice_list()

    def test_instance_caches_do_not_share_account_inventories(self):
        second = service_elevenlabscustom.ElevenLabsCustom()
        second.configure({'api_key': 'second-key'})
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory('first')),
                response(models()), response(inventory('second'))]):
            self.assertEqual(self.service.voice_list()[0].voice_key['voice_id'], 'first')
            self.assertEqual(second.voice_list()[0].voice_key['voice_id'], 'second')
            self.service.configure({'api_key': 'new-first-key'})
            self.assertEqual(second.voice_list()[0].voice_key['voice_id'], 'second')


    def test_mixed_valid_and_malformed_voices_preserve_valid_voices(self):
        voice_data = inventory()
        voice_data['voices'] += [None, {}, dict(inventory()['voices'][0], labels=None)]
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(voice_data)]):
            self.assertEqual(len(self.service.voice_list()), 1)

    def test_account_change_during_successful_discovery_discards_old_result(self):
        calls = []
        def get(url, headers, timeout):
            calls.append(headers['xi-api-key'])
            if len(calls) == 1:
                self.service.configure({'api_key': 'account-b-key'})
                return response(models())
            if len(calls) == 2:
                return response(inventory('account-a'))
            return response(models()) if len(calls) == 3 else response(inventory('account-b'))
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=get):
            with self.assertRaises(errors.ServiceVoiceDiscoveryError) as caught:
                self.service.voice_list()
            self.assertIn('Configuration changed', str(caught.exception))
            self.assertEqual(self.service.voice_list()[0].voice_key['voice_id'], 'account-b')
        self.assertEqual(calls, ['test-key', 'test-key', 'account-b-key', 'account-b-key'])

    def test_account_change_during_failed_discovery_does_not_poison_new_account(self):
        def fail_after_reconfigure(url, headers, timeout):
            self.service.configure({'api_key': 'account-b-key'})
            raise requests.exceptions.Timeout()
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=fail_after_reconfigure):
            with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                self.service.voice_list()
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory('account-b'))]):
            self.assertEqual(self.service.voice_list()[0].voice_key['voice_id'], 'account-b')


class TestVoiceDiscoveryRecovery(unittest.TestCase):
    def setUp(self):
        self.service = service_elevenlabscustom.ElevenLabsCustom()
        self.cloud = Mock()
        self.manager = servicemanager.ServiceManager('', '', False, self.cloud)
        self.manager.services = {self.service.name: self.service}
        self.configuration = config_models.Configuration()
        self.configuration.set_service_enabled(self.service.name, True)
        self.configuration.set_service_configuration_key(self.service.name, 'api_key', 'test-key')
        self.manager.configure(self.configuration)
        self.saved_id = voice.TtsVoiceId_v3(
            service=self.service.name, voice_key={'model_id': 'test-model', 'voice_id': 'test-voice'})

    def test_manager_configure_recovers_failure_without_restart(self):
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=requests.exceptions.Timeout()):
            with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                self.manager.full_voice_list()
        self.configuration.set_service_configuration_key(self.service.name, 'api_key', 'corrected-key')
        self.manager.configure(self.configuration)
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory())]):
            self.assertEqual(self.manager.locate_voice(self.saved_id).voice_id, self.saved_id)

    def test_manager_and_saved_voice_lookups_respect_inventory_refresh(self):
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory())]):
            self.manager.locate_voice(self.saved_id)
        self.configuration.set_service_configuration_key(self.service.name, 'api_key', 'other-account-key')
        self.manager.configure(self.configuration)
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory('different-voice'))]):
            with self.assertRaises(errors.VoiceIdNotFound):
                self.manager.locate_voice(self.saved_id)
            self.assertEqual(self.manager.full_voice_list()[0].voice_key['voice_id'], 'different-voice')

    def test_provider_failure_does_not_hide_other_providers_or_rewrite_selections(self):
        other_voice = voice.TtsVoice_v3('Other', {'name': 'other'}, {}, 'Other',
                                       constants.Gender.Female, [languages.AudioLanguage.en_US],
                                       constants.ServiceFee.free)
        other = Mock(enabled=True)
        other.voice_list.return_value = [other_voice]
        self.manager.services['Other'] = other
        selection = config_models.VoiceSelectionRandom()
        selection.add_voice(config_models.VoiceWithOptionsRandom(self.saved_id, {'speed': 1.1}, 3))
        before = copy.deepcopy(selection.serialize())
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=requests.exceptions.Timeout()) as get:
            self.assertEqual(self.manager.full_voice_list(), [other_voice])
            with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                self.manager.locate_voice(self.saved_id)
            with self.assertRaises(errors.ServiceVoiceDiscoveryError):
                self.manager.deserialize_voice(before['voice_list'][0]['voice_id'])
            self.assertEqual(self.manager.full_voice_list('Other'), [other_voice])
            self.assertEqual(get.call_count, 1)
        self.assertEqual(selection.serialize(), before)

    def test_manager_does_not_pin_an_expired_inventory_or_saved_voice(self):
        clock = Clock()
        self.service._voice_cache = cachetools.TTLCache(1, 600, timer=clock)
        self.service._voice_error_cache = cachetools.TTLCache(1, 30, timer=clock)
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory()),
                response(models()), response(inventory('new-voice'))]) as get:
            self.manager.locate_voice(self.saved_id)
            clock.now = 601
            with self.assertRaises(errors.VoiceIdNotFound):
                self.manager.locate_voice(self.saved_id)
            self.assertEqual(self.manager.full_voice_list()[0].voice_key['voice_id'], 'new-voice')
            self.assertEqual(get.call_count, 4)

    def test_manager_configure_refreshes_a_successful_empty_inventory(self):
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response({'voices': []})]):
            self.assertEqual(self.manager.full_voice_list(), [])
        self.manager.configure(self.configuration)
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory())]):
            self.assertEqual(len(self.manager.full_voice_list()), 1)

    def test_static_provider_inventory_is_cached_and_invalidated_by_configuration(self):
        other_voice = voice.TtsVoice_v3('Other', {'name': 'other'}, {}, 'Other',
                                       constants.Gender.Female, [languages.AudioLanguage.en_US],
                                       constants.ServiceFee.free)
        other = Mock(enabled=True)
        other.voice_list_is_dynamic.return_value = False
        other.voice_list.return_value = [other_voice]
        self.manager.services['Other'] = other
        self.assertEqual(self.manager.locate_voice(other_voice.voice_id), other_voice)
        self.assertEqual(self.manager.locate_voice(other_voice.voice_id), other_voice)
        other.voice_list.assert_called_once()
        self.manager.configure(self.configuration)
        self.assertEqual(self.manager.locate_voice(other_voice.voice_id), other_voice)
        self.assertEqual(other.voice_list.call_count, 2)

    def test_disabled_service_does_not_return_a_previously_resolved_voice(self):
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=[
                response(models()), response(inventory())]):
            self.manager.locate_voice(self.saved_id)
        self.configuration.set_service_enabled(self.service.name, False)
        self.manager.configure(self.configuration)
        with patch.object(service_elevenlabscustom.requests, 'get') as get:
            with self.assertRaises(errors.VoiceIdNotFound):
                self.manager.locate_voice(self.saved_id)
            get.assert_not_called()
