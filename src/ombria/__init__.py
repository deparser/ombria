"""Ombria: use LLMs through OpenRouter or any OpenAI-compatible API while masking sensitive data."""

import logging

# Importing Presidio loads torch, which warns on macOS that a feature of distributed training is missing. Ombria does no
# distributed training, and the warning looks like an error to the user, so it is silenced before any import.
logging.getLogger("torch.distributed.elastic.multiprocessing.redirects").setLevel(logging.ERROR)
