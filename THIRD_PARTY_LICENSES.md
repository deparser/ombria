# Models and third-party licenses

The detectors of names run on your computer. Their licenses and the data they were trained on:

| Component | License | Notes |
|---|---|---|
| [Project-Bastion/multilingual-pii-detector](https://huggingface.co/Project-Bastion/multilingual-pii-detector) | Apache-2.0 | Fine-tuned from [xlm-roberta-base](https://huggingface.co/FacebookAI/xlm-roberta-base) (MIT). Trained on [gretelai/synthetic_pii_finance_multilingual](https://huggingface.co/datasets/gretelai/synthetic_pii_finance_multilingual) (Apache-2.0), [gretelai/gretel-pii-masking-en-v1](https://huggingface.co/datasets/gretelai/gretel-pii-masking-en-v1) (Apache-2.0) and [nvidia/Nemotron-PII](https://huggingface.co/datasets/nvidia/Nemotron-PII) (CC BY 4.0, © NVIDIA) |
| [urchade/gliner_multi_pii-v1](https://huggingface.co/urchade/gliner_multi_pii-v1) | Apache-2.0 | Fine-tuned from [urchade/gliner_multi-v2.1](https://huggingface.co/urchade/gliner_multi-v2.1) (Apache-2.0), whose encoder is [mdeberta-v3-base](https://huggingface.co/microsoft/mdeberta-v3-base) (MIT). Trained on [urchade/synthetic-pii-ner-mistral-v1](https://huggingface.co/datasets/urchade/synthetic-pii-ner-mistral-v1) (Apache-2.0), text generated with a Mistral model: check the terms of that model if you redistribute the weights. Earlier GLiNER releases (v0 and v1) are CC BY-NC 4.0 and must not be used |
| [Systran/faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small) | MIT | Optional, for speech to text. Converted from [openai/whisper-small](https://huggingface.co/openai/whisper-small) (Apache-2.0) |

The license of each model was read from its Hugging Face page on 2026-12-20 (also for the base models); check it again
before you redistribute a model. The models are not part of this repository.

**spaCy** is used as a library only: Presidio needs it, and the masker gives it a blank pipeline and reads its list of
English stop words. No spaCy language model is downloaded or used. To tell ordinary words from names, the masker reads
the word frequencies of the tokenizer that comes with the Bastion model.

Libraries: [Presidio](https://github.com/microsoft/presidio) (MIT), [spaCy](https://spacy.io) (MIT, blank pipeline
only), [GLiNER](https://github.com/urchade/GLiNER) (Apache-2.0), [Transformers](https://github.com/huggingface/transformers)
(Apache-2.0), [PyTorch](https://pytorch.org) (BSD-3-Clause), [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
(MIT), [pywebview](https://pywebview.flowrl.com) (BSD-3-Clause), [CodeMirror 6](https://codemirror.net) (MIT),
[xterm.js](https://xtermjs.org) (MIT), [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (MIT),
[OpenAI Python SDK](https://github.com/openai/openai-python) (Apache-2.0, used to talk to OpenRouter),
[huggingface_hub](https://github.com/huggingface/huggingface_hub) (Apache-2.0),
[sentencepiece](https://github.com/google/sentencepiece) (Apache-2.0), [protobuf](https://github.com/protocolbuffers/protobuf)
(BSD-3-Clause), [pypdf](https://github.com/py-pdf/pypdf) (BSD-3-Clause),
[python-docx](https://github.com/python-openxml/python-docx) (MIT), [openpyxl](https://foss.heptapod.net/openpyxl/openpyxl)
(MIT), [xlrd](https://github.com/python-excel/xlrd) (BSD), and [PyObjC](https://github.com/ronaldoussoren/pyobjc) for the
Vision framework on macOS (MIT). The licenses of the Python packages were read from their installed metadata on
2026-12-20; the web libraries keep their license files in `src/ombria/app/static/vendor/`.
