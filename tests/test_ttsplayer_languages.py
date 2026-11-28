from hypertts_addon import languages


def test_tts_tag_language_names():
    language_names = languages.get_tts_tag_language_names()
    # AudioLanguage names are all registered
    assert 'zh_HK' in language_names
    assert 'en_US' in language_names
    assert len(language_names) >= len(languages.AudioLanguage)
    # Cantonese code used by Android TTS engines, so a single tag works on AnkiDroid and desktop
    assert 'yue_HK' in language_names
    # aliases must not duplicate an AudioLanguage name
    assert len(language_names) == len(set(language_names))
