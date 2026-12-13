from hypertts_addon import languages
from hypertts_addon import tts_tag_languages


def test_tts_tag_language_names():
    language_names = tts_tag_languages.get_tts_tag_language_names()
    # AudioLanguage names are all registered
    assert 'zh_HK' in language_names
    assert 'en_US' in language_names
    assert len(language_names) >= len(languages.AudioLanguage)
    # Cantonese code used by Android TTS engines, so a single tag works on AnkiDroid and desktop
    assert 'yue_HK' in language_names
    # aliases must not duplicate an AudioLanguage name
    assert len(language_names) == len(set(language_names))


def test_player_registers_tts_tag_voices():
    from hypertts_addon import constants
    from hypertts_addon import ttsplayer
    player = ttsplayer.AnkiHyperTTSPlayer(None, None)
    voices = player.get_available_voices()
    assert all(voice.name == constants.TTS_TAG_VOICE for voice in voices)
    voice_langs = [voice.lang for voice in voices]
    assert 'zh_HK' in voice_langs
    assert 'yue_HK' in voice_langs
    assert 'gcf_GP' in voice_langs
