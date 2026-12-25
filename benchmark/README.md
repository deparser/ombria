# Benchmark of the masking

How much sensitive data Ombria leaves in clear, and how much it masks in excess, measured on invented texts of this
repository and on public datasets.

```sh
uv sync --extra models
uv run ombria-models --download                      # the two detector models, once
uv run python -m benchmark.run                       # every set: about an hour on a Mac M4, most of it for RedactionBench
uv run python -m benchmark.run --sets held-out --problems   # one set, with each value missed or masked in excess
uv run python -m benchmark.run --rules-only          # without the models
```

The figures are written in [results/](results), one file per set. The public datasets are downloaded from Hugging Face
in `benchmark/data` (about 55 MB), at a fixed revision and with a checksum. Nothing is sent.

## The sets

| Set | Texts | What it is |
|---|---|---|
| `development` | 19, mostly Italian | Invented by us and used while the rules were written: its figures are optimistic. Four have nothing to mask |
| `held-out` | 21, mostly Italian | Invented by us only to measure. Five have nothing to mask |
| `nym-it`, `nym-en` | 500 and 500 | The first Italian and English texts of the test split of [NYM](https://huggingface.co/datasets/Wismut/nym-pii-multilingual-data) (MIT): synthetic, with typos and noise on purpose |
| `redaction-bench` | 200, English | [RedactionBench](https://huggingface.co/datasets/RedactionBench/RedactionBench) (CC BY 4.0, [paper](https://arxiv.org/abs/2606.18782)): documents marked by hand, half of them real public ones |

The two detector models declare the data they were trained on, and none of these sets is in it. The Gretel and Nemotron
datasets are left out for this reason: [one of the models was trained on them](../THIRD_PARTY_LICENSES.md).

## The figures

- **Characters left in clear** (`leaked_characters`): of all the letters and digits of the sensitive values, the share
  that is not masked. It is the main figure. `leaked_characters_95` says how much it depends on the texts picked (95%
  bootstrap interval).
- **Fully masked**: the values with no letter or digit in clear. The type of the placeholder is not judged: a
  driver license masked as an identity card is hidden all the same.
- **Masked in excess**: masks that touch no labeled value, also for each 1,000 words. In NYM some of them are right and
  the label is missing.
- **On every label** (`leaked_characters_every_label`): NYM also labels values that Ombria does not look for, such as
  dates, times, countries and user names, or masks only after the words that announce them, such as customer and
  employee numbers. This figure counts them too.
- **R-Score**, for RedactionBench only: from 0 to 1, computed by the program of its authors. It rewards what must be
  hidden and takes away for what should stay. `mandatory_masked` is the share of the values that must be hidden and are.
  The public ranking sets the threshold of each model for the best result on these same documents; Ombria runs with the
  thresholds of the app.

## Limits

- **NYM is made from templates**, filled with random values. Many texts look alike, so the real uncertainty is larger than
  the interval says, and some Italian texts have codes in the American format.
- **Some rules were written after a first measure** on NYM, and tried on other texts of the same dataset, not on the
  1,000 measured here: the figures say how Ombria does on texts of this kind, more than on any text.
- **The language of the NYM texts is guessed** from their common words, because the dataset does not give it.
- **The held-out texts are few**, and written by the authors of Ombria.
- **No set is made of real private documents.** Good figures here are not a guarantee on your data.
- **To keep the figures honest**, do not tune the masker on `held-out`: when a text there leads to a new rule, move it to
  `development` and write another one.
