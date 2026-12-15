import requests

from hypertts_addon import voice
from hypertts_addon import service
from hypertts_addon import errors
from hypertts_addon import constants
from hypertts_addon import options
from hypertts_addon import logging_utils
logger = logging_utils.get_child_logger(__name__)

# documentation: https://marketplace.fptcloud.com/en/models/fpt-tts-pro
FPTAI_TTS_URL = 'https://mkp-api.fptcloud.com/v1/audio/speech'
FPTAI_TTS_MODEL = 'FPT.TTS-pro'

# the API rejects anything outside this range with
# "Invalid speed value. Must be float number between 0.5 and 2.0"
FPTAI_VOICE_SPEED_DEFAULT = 1.0
FPTAI_VOICE_SPEED_MIN = 0.5
FPTAI_VOICE_SPEED_MAX = 2.0

# every format is produced natively by the API: 'opus' returns Ogg Opus (audio/ogg).
# the API also accepts 'wav' and 'flac', and rejects 'ogg', 'aac' and 'pcm' with a 422.
FPTAI_RESPONSE_FORMAT = {
    options.AudioFormat.mp3: 'mp3',
    options.AudioFormat.ogg_opus: 'opus',
}

class FptAi(service.ServiceBase):
    CONFIG_API_KEY = 'api_key'

    def __init__(self):
        service.ServiceBase.__init__(self)

    def cloudlanguagetools_enabled(self):
        return True

    @property
    def service_type(self) -> constants.ServiceType:
        return constants.ServiceType.tts

    @property
    def service_fee(self) -> constants.ServiceFee:
        return constants.ServiceFee.paid

    def configuration_options(self):
        return {
            self.CONFIG_API_KEY: str,
        }

    def voice_list(self):
        return self.basic_voice_list()

    def get_tts_audio(self, source_text, voice: voice.VoiceBase, voice_options):
        api_key = self.get_configuration_value_mandatory(self.CONFIG_API_KEY)

        audio_format_str = voice_options.get(options.AUDIO_FORMAT_PARAMETER, options.AudioFormat.mp3.name)
        audio_format = options.AudioFormat[audio_format_str]
        if audio_format not in FPTAI_RESPONSE_FORMAT:
            raise errors.ServiceInputError(source_text, voice, f'FPT.AI does not support audio format {audio_format_str}')

        data = {
            'model': FPTAI_TTS_MODEL,
            'input': source_text,
            'voice': voice.voice_key['voice_id'],
            'response_format': FPTAI_RESPONSE_FORMAT[audio_format],
        }

        speed = float(voice_options.get('speed', FPTAI_VOICE_SPEED_DEFAULT))
        speed = max(FPTAI_VOICE_SPEED_MIN, min(FPTAI_VOICE_SPEED_MAX, speed))
        if speed != FPTAI_VOICE_SPEED_DEFAULT:
            data['speed'] = speed

        headers = {
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
        }

        logger.debug(f'Sending request to FPT.AI API with data: {data}')

        response = requests.post(
            FPTAI_TTS_URL,
            headers=headers,
            json=data,
            timeout=constants.RequestTimeout
        )

        if response.status_code == 200:
            return response.content

        error_message = f'FPT.AI API error (status {response.status_code}): {response.text}'
        logger.error(error_message)
        raise errors.RequestError(source_text, voice, error_message)
