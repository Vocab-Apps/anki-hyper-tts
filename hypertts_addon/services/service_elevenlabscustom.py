import sys
import requests
import pprint
import json
import cachetools


from hypertts_addon import voice
from hypertts_addon import languages
from hypertts_addon import service
from hypertts_addon import errors
from hypertts_addon import constants
from hypertts_addon import options
from hypertts_addon.services import elevenlabs_common
from hypertts_addon import logging_utils
logger = logging_utils.get_child_logger(__name__)

# elevenlabs v3 requires discrete values for stability
DEFAULT_STABILITY = 0.5
DEFAULT_SIMILARITY_BOOST = 0.75

VOICE_OPTIONS = {
    'stability' : {
        'type': options.ParameterType.number.name,
        'min': 0.0,
        'max': 1.0,
        'default': DEFAULT_STABILITY
    },
    'similarity_boost' : {
        'type': options.ParameterType.number.name,
        'min': 0.0,
        'max': 1.0,
        'default': DEFAULT_SIMILARITY_BOOST
    },
    'style' : {
        'type': options.ParameterType.number.name,
        'min': 0.0,
        'max': 1.0,
        'default': 0.0
    },
    'speed' : {
        'type': options.ParameterType.number.name,
        'min': 0.7,
        'max': 1.2,
        'default': 1.0
    },
    'use_speaker_boost' : {
        'type': options.ParameterType.list.name,
        'values': ['true', 'false'],
        'default': 'false'
    },
    'language_code' : {
        'type': options.ParameterType.text.name,
        'default': ''
    },
    'format' : {
        'type': options.ParameterType.list.name,
        'values': ['mp3', 'ogg_opus'],
        'default': 'mp3'
    },
}

GENDER_MAP = {
    'male': constants.Gender.Male,
    'female': constants.Gender.Female,
    'non-binary': constants.Gender.Any,
    'neutral': constants.Gender.Any
}

"""For custom voices user customer's own API keys"""
class ElevenLabsCustom(service.ServiceBase):
    CONFIG_API_KEY = 'api_key'

    def __init__(self):
        service.ServiceBase.__init__(self)
        self._reset_voice_caches()

    def _reset_voice_caches(self):
        # Replace the caches so an in-flight request for an old configuration
        # cannot repopulate the current account's inventory or error cooldown.
        self._voice_cache = cachetools.TTLCache(maxsize=1, ttl=600)
        self._voice_error_cache = cachetools.TTLCache(maxsize=1, ttl=30)

    def voice_list_is_dynamic(self):
        return True

    def cloudlanguagetools_enabled(self):
        return False

    @property
    def service_type(self) -> constants.ServiceType:
        return constants.ServiceType.tts

    @property
    def service_fee(self) -> constants.ServiceFee:
        return constants.ServiceFee.paid

    def configuration_options(self):
        return {
            self.CONFIG_API_KEY: str
        }

    def configure(self, config):
        self._config = config
        self._reset_voice_caches()
        self.api_key = self.get_configuration_value_mandatory(self.CONFIG_API_KEY)

    def get_headers(self):
        api_key = self.get_configuration_value_mandatory(self.CONFIG_API_KEY)
        headers = {
            "Accept": "application/json",
            "xi-api-key": api_key
        }
        return headers

    def get_audio_language(self, language_id):
        logger.debug(f'processing language_id: {language_id}')
        override_map = {
            'pt': languages.AudioLanguage.pt_PT,
            'en-uk': languages.AudioLanguage.en_GB,
            'zh': languages.AudioLanguage.zh_CN,
            'id': languages.AudioLanguage.id_ID,
            'as': languages.AudioLanguage.as_IN, # Assamese
            'or': languages.AudioLanguage.or_IN, # Odia
            'is': languages.AudioLanguage.is_IS, # Icelandic,
            'jv': languages.AudioLanguage.jv_ID, # Javanese,
            'sr': languages.AudioLanguage.sr_RS, # Serbian
            'sd': languages.AudioLanguage.sd_PK, # Sindhi
        }
        if language_id in override_map:
            return override_map[language_id]
        # try to reconstruct AudioLanguage
        language_id_components = language_id.split('-')
        if len(language_id_components) != 2:
            language_enum = languages.Language[language_id]
            audio_language_enum = languages.AudioLanguageDefaults[language_enum]
            return audio_language_enum
        else:
            modified_language_id = language_id_components[0] + '_' + language_id_components[1].upper()
            logger.debug(f'modified_language_id: {modified_language_id}')
            audio_language_enum = languages.AudioLanguage[modified_language_id]
            return audio_language_enum

    def voice_list_cached(self):
        success_cache = self._voice_cache
        error_cache = self._voice_error_cache
        try:
            return success_cache['voices']
        except KeyError:
            pass
        try:
            cached_error = error_cache['error']
        except KeyError:
            cached_error = None
        if cached_error is not None:
            raise errors.ServiceVoiceDiscoveryError(self.name, cached_error)
        try:
            voices = self._build_voice_list()
        except Exception as e:
            if success_cache is not self._voice_cache:
                raise errors.ServiceVoiceDiscoveryError(self.name, 'Configuration changed during discovery. Please try again.') from None
            # Never include request headers, response bodies or raw exception
            # strings: these can contain credentials or private account data.
            if isinstance(e, requests.exceptions.HTTPError):
                status = e.response.status_code if e.response is not None else None
                if status in (400, 401, 403):
                    message = (f'ElevenLabs returned HTTP {status}. Check the API key, '
                               'Models access and Voices read permissions in Services Configuration, '
                               'then save the configuration to retry immediately.')
                else:
                    message = f'ElevenLabs returned HTTP {status}. Try again in 30 seconds.'
            elif isinstance(e, requests.exceptions.InvalidHeader):
                message = 'Check the API key for stray whitespace or newlines in Services Configuration, then save to retry.'
            elif isinstance(e, requests.exceptions.RequestException):
                message = 'Could not reach ElevenLabs. Check your connection and try again in 30 seconds.'
            else:
                message = 'ElevenLabs returned an unexpected voice discovery response. Try again in 30 seconds.'
            error = errors.ServiceVoiceDiscoveryError(self.name, message)
            # A short, separate failure cooldown bounds requests during outages.
            error_cache['error'] = message
            logger.warning(str(error))
            raise error from None
        if success_cache is not self._voice_cache:
            raise errors.ServiceVoiceDiscoveryError(self.name, 'Configuration changed during discovery. Please try again.')
        success_cache['voices'] = voices
        return voices

    def _build_voice_list(self):
        # Use one configuration snapshot for both endpoints.
        headers = self.get_headers()
        url = "https://api.elevenlabs.io/v1/models"
        response = requests.get(url, headers=headers, timeout=constants.RequestTimeout)
        response.raise_for_status()
        model_data = response.json()
        if not isinstance(model_data, list):
            raise ValueError('Expected a model list')
        for model in model_data:
            if (not isinstance(model, dict)
                    or not isinstance(model.get('can_do_text_to_speech'), bool)):
                raise ValueError('Invalid model metadata')
            if model['can_do_text_to_speech'] and (
                    not isinstance(model.get('model_id'), str) or not model['model_id']
                    or not isinstance(model.get('name'), str) or not model['name']):
                raise ValueError('Invalid TTS model identity')

        # only retain models which can do text to speech
        model_data = [model for model in model_data if model['can_do_text_to_speech']]

        url = "https://api.elevenlabs.io/v1/voices"
        response = requests.get(url, headers=headers, timeout=constants.RequestTimeout)
        response.raise_for_status()
        voice_response = response.json()
        if not isinstance(voice_response, dict) or not isinstance(voice_response.get('voices'), list):
            raise ValueError('Expected a voice list')
        voice_data = voice_response['voices']
        result = []
        for model in model_data:
            model_id = model['model_id']
            model_name = model['name']
            model_short_name = model_name.replace('Eleven ', '').strip()
            for voice_entry in voice_data:
                try:
                    if (not isinstance(voice_entry, dict)
                            or not isinstance(voice_entry.get('voice_id'), str) or not voice_entry['voice_id']
                            or not isinstance(voice_entry.get('name'), str) or not voice_entry['name']
                            or not isinstance(voice_entry.get('labels'), dict)):
                        raise ValueError('Invalid voice metadata')
                    voice_name = voice_entry['name']
                    voice_id = voice_entry['voice_id']
                    voice_description = voice_entry.get('description', '')
                    voice_key = {
                        'voice_id': voice_id,
                        'model_id': model_id
                    }
                    audio_languages = []
                    for language_record in model['languages']:
                        logger.debug(f'processing voice: name: {voice_name} id: {voice_id} description: {voice_description} model_id: {model_id} language_record: {language_record}')
                        language_id = language_record['language_id']
                        audio_language_enum = self.get_audio_language(language_id)
                        audio_languages.append(audio_language_enum)
                    
                    # sometimes gender is not present, default to male
                    gender_str = voice_entry['labels'].get('gender', 'male')
                    gender = GENDER_MAP[gender_str]
                    name = f'{voice_name} ({model_short_name})'
                    result.append(voice.TtsVoice_v3(
                        name=name,
                        gender=gender,
                        audio_languages=audio_languages,
                        service=self.name,
                        voice_key=voice_key,
                        options=VOICE_OPTIONS,
                        service_fee=self.service_fee
                    ))
                except Exception:
                    logger.warning(f'ElevenLabsCustom: could not process a voice for model {model_id}')

        if model_data and voice_data and not result:
            raise ValueError('No voice/model combination could be processed')
        return result

    def voice_list(self):
        return self.voice_list_cached()


    def get_tts_audio(self, source_text, voice: voice.TtsVoice_v3, voice_options):

        voice_id = voice.voice_key['voice_id']
        url = f'https://api.elevenlabs.io/v1/text-to-speech/{voice_id}'

        # Handle audio format
        audio_format_str = voice_options.get(options.AUDIO_FORMAT_PARAMETER, voice.options.get(options.AUDIO_FORMAT_PARAMETER, {}).get('default', 'mp3'))
        output_format = elevenlabs_common.get_output_format(audio_format_str)

        headers = self.get_headers()
        headers['Accept'] = "audio/mpeg"

        use_speaker_boost_str = voice_options.get('use_speaker_boost', voice.options.get('use_speaker_boost', {}).get('default', 'false'))

        data = {
            "text": source_text,
            "model_id": voice.voice_key['model_id'],
            "voice_settings": {
                "stability": voice_options.get('stability', voice.options['stability']['default']),
                "similarity_boost": voice_options.get('similarity_boost', voice.options['similarity_boost']['default']),
                "style": voice_options.get('style', voice.options.get('style', {}).get('default', 0.0)),
                "speed": voice_options.get('speed', voice.options.get('speed', {}).get('default', 1.0)),
                "use_speaker_boost": use_speaker_boost_str == 'true'
            }
        }

        # Add language_code if provided and not empty
        language_code = voice_options.get('language_code', voice.options.get('language_code', {}).get('default', ''))
        if language_code:
            data['language_code'] = language_code

        response = elevenlabs_common.post_with_output_format_fallback(url, output_format, data, headers)
        if response.status_code != 200:
            error_message = f'{self.name}: error processing TTS request: {response.status_code} {response.text}'
            logger.warning(error_message)
            if response.status_code in (401, 402):
                raise errors.ServicePermissionError(source_text, voice, error_message)
            if response.status_code == 400:
                # ElevenLabs returns 400 for permanent input-validation failures
                # such as unsupported language_code or input_text_empty after it
                # strips speaker tags and emojis. These should not be retried.
                # Sentry ANKI-HYPER-TTS-HGT, ANKI-HYPER-TTS-KPC.
                raise errors.ServiceInputError(source_text, voice, error_message)
            raise errors.RequestError(source_text, voice, error_message)

        return response.content
