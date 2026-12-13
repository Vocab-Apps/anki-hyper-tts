# language codes registered with the Anki {{tts}} tag.
# kept separate from languages.py, which is regenerated from cloudlanguagetools.

from . import languages

# additional language codes accepted in {{tts}} tags, on top of the AudioLanguage names.
# these are codes which other platforms (AnkiDroid / Android TTS, AnkiMobile) need in order
# to pick the right voice. HyperTTS ignores the language code when playing a tag (the voice comes
# from the hypertts_preset), so registering them lets a single tag work on all platforms.
TTSTagLanguageAliases = [
    'yue_HK', # Cantonese on Android TTS engines (Google TTS), AudioLanguage uses zh_HK
]

def get_tts_tag_language_names():
    audio_language_names = [audio_language.name for audio_language in languages.AudioLanguage]
    # skip an alias once languages.py gains an AudioLanguage of the same name
    aliases = [alias for alias in TTSTagLanguageAliases if alias not in audio_language_names]
    return audio_language_names + aliases
