from .base import TTSTests
from hypertts_addon import languages


class TestFptAi(TTSTests):

    def test_fptai(self):
        # pytest tests/test_tts_services/ -k 'TestFptAi and test_fptai'
        # 'Tôi bị mất cái ví.' was misheard by whisper for 5 of the 9 FptAi voices;
        # this sentence is transcribed correctly for all of them
        self.random_voice_test('FptAi', languages.AudioLanguage.vi_VN, 'Hôm nay trời đẹp quá.')

    def test_fptai_ogg_opus(self):
        # pytest tests/test_tts_services/ -k 'TestFptAi and test_fptai_ogg_opus'
        voice_list = self.manager.full_voice_list()
        selected_voice = self.pick_random_voice(voice_list, 'FptAi', languages.AudioLanguage.vi_VN)
        self.verify_audio_output(selected_voice, languages.AudioLanguage.vi_VN, 'Hôm nay trời đẹp quá.',
                                 voice_options={'format': 'ogg_opus'})


class TestFptAiCLT(TestFptAi):
    CONFIG_MODE = 'clt'
