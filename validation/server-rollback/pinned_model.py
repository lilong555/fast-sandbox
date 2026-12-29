"""Use the test preset's exact model without warming unrelated models."""
import os
from pathlib import Path

from utils import ServerPreset

preset = ServerPreset.tinyllama2


def local_tiny():
    instance = preset()
    assert instance.model_hf_repo == "ggml-org-dev/test-model-stories260K"
    instance.model_hf_repo = None
    instance.model_hf_file = None
    instance.model_file = os.environ["STORIES_MODEL"]
    assert Path(instance.model_file).is_file()
    if os.getenv("DRAFT") == "same":
        instance.model_draft = instance.model_file
        instance.spec_type = "draft-simple"
        instance.spec_draft_n_min = 1
        instance.spec_draft_n_max = 4
    return instance


ServerPreset.tinyllama2 = staticmethod(local_tiny)
ServerPreset.load_all = staticmethod(lambda: None)
