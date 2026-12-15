import os
import tempfile
import unittest
from functools import lru_cache
from types import SimpleNamespace
from audiobook_generator.config.general_config import GeneralConfig


def get_azure_config():
    args = SimpleNamespace(
        input_file='examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub',
        output_folder='output',
        preview=False,
        output_text=False,
        output_m4b=False,
        title_mode='auto',
        log='INFO',
        newline_mode='double',
        chapter_start=1,
        chapter_end=-1,
        remove_endnotes=False,
        remove_reference_numbers=False,
        remove_urls=False,
        footnote_mode='keep',
        zh_convert='none',
        search_and_replace_file="",
        tts='azure',
        language='en-US',
        voice_name='en-US-GuyNeural',
        output_format='audio-24khz-48kbitrate-mono-mp3',
        model_name='',
        break_duration='1250'
    )
    return GeneralConfig(args)


def get_openai_config():
    args = SimpleNamespace(
        input_file='examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub',
        output_folder='output',
        preview=False,
        output_text=False,
        output_m4b=False,
        log='INFO',
        newline_mode='double',
        chapter_start=1,
        chapter_end=-1,
        remove_endnotes=False,
        remove_reference_numbers=False,
        remove_urls=False,
        footnote_mode='keep',
        zh_convert='none',
        search_and_replace_file="",
        tts='openai',
        language='en-US',
        voice_name='echo',
        output_format='mp3',
        model_name='tts-1',
        speed=1.0
    )
    return GeneralConfig(args)


@lru_cache(maxsize=None)
def can_create_symlinks() -> bool:
    """Windows only lets administrators, or users in Developer Mode, create symbolic links."""
    with tempfile.TemporaryDirectory() as directory:
        try:
            os.symlink(os.path.join(directory, "target"), os.path.join(directory, "link"))
        except (OSError, NotImplementedError):
            return False
    return True


requires_symlinks = unittest.skipUnless(
    can_create_symlinks(), "creating symbolic links needs administrator rights or Developer Mode on Windows")
