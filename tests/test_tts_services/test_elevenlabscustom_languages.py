"""Offline regression tests for model language metadata in ElevenLabsCustom."""
import unittest
from unittest.mock import Mock, patch

from hypertts_addon import languages
from hypertts_addon.services import service_elevenlabscustom


class TestElevenLabsCustomLanguages(unittest.TestCase):
    def setUp(self):
        self.service = service_elevenlabscustom.ElevenLabsCustom()
        self.service.configure({'api_key': 'test-key'})

    def discover(self, language_records):
        models = [
            {'model_id': model_id, 'name': name, 'can_do_text_to_speech': True,
             'languages': language_records}
            for model_id, name in [('eleven_v4', 'Eleven v4'),
                                   ('eleven_v4_turbo', 'Eleven v4 Turbo')]
        ]
        voices = [
            {'voice_id': 'voice-a', 'name': 'A', 'labels': {'gender': 'female'}},
            {'voice_id': 'voice-b', 'name': 'B', 'labels': {'gender': 'male'}},
        ]
        responses = [Mock(), Mock()]
        responses[0].json.return_value = models
        responses[1].json.return_value = {'voices': voices}
        with patch.object(service_elevenlabscustom.requests, 'get', side_effect=responses):
            result = self.service._build_voice_list()
        self.assertEqual({(v.voice_key['model_id'], v.voice_key['voice_id']) for v in result},
                         {(m['model_id'], v['voice_id']) for m in models for v in voices})
        return result

    def test_recognized_languages_are_preserved(self):
        voices = self.discover([{'language_id': 'en'}, {'language_id': 'or'},
                                {'language_id': 'en-uk'}])
        for voice in voices:
            self.assertEqual(voice.audio_languages,
                             [languages.AudioLanguage.en_US, languages.AudioLanguage.or_IN,
                              languages.AudioLanguage.en_GB])

    def test_unknown_languages_do_not_discard_voices(self):
        for records in [
            [{'language_id': 'gcf'}, {'language_id': 'en'}],
            [{'language_id': 'en'}, {'language_id': 'gcf'}, {'language_id': 'or'}],
            [{'language_id': 'en'}, {'language_id': 'not-a-known-code'}],
        ]:
            with self.subTest(records=records):
                with self.assertLogs(service_elevenlabscustom.logger, level='WARNING') as logs:
                    voices = self.discover(records)
                self.assertEqual(len(logs.output), 2)  # Once per model, not once per voice.
                self.assertTrue(any('eleven_v4' in line for line in logs.output))
                expected = [languages.AudioLanguage.en_US]
                if any(r['language_id'] == 'or' for r in records):
                    expected.append(languages.AudioLanguage.or_IN)
                for voice in voices:
                    self.assertEqual(voice.audio_languages, expected)

    def test_no_recognized_languages_keeps_voice_identity_without_inventing_a_language(self):
        for records in [[{'language_id': 'gcf'}], []]:
            with self.subTest(records=records):
                voices = self.discover(records)
                for voice in voices:
                    self.assertEqual(voice.audio_languages, [])
                    self.assertEqual(voice.get_languages(), [])

    def test_malformed_language_records_do_not_hide_valid_languages(self):
        voices = self.discover([None, 'en', {}, {'language_id': None},
                                {'language_id': []}, {'language_id': 42},
                                {'language_id': ''}, {'language_id': 'en'}])
        for voice in voices:
            self.assertEqual(voice.audio_languages, [languages.AudioLanguage.en_US])

    def test_malformed_language_container_keeps_voice_identity(self):
        for records in [None, {}, 'en']:
            with self.subTest(records=records):
                voices = self.discover(records)
                self.assertTrue(all(v.audio_languages == [] for v in voices))
