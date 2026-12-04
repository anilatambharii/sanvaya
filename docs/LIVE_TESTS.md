# Live tests

What has been tried against real services, when, and what has not. Everything else in the tests
uses simulated providers, which show only that Sanvaya follows our reading of a provider's wire
format.

## Anthropic: tried on 2026-12-02

Script: [tests/live/anthropic_live.py](../tests/live/anthropic_live.py). It is not part of the test
suite or CI, because it spends money. It starts Sanvaya on this machine, with a hard budget on each
route, and needs `SANVAYA_LIVE=1` and a secrets file.

**Models:** `claude-haiku-5-5` for chat and for agent runs, and `claude-sonnet-5-5` for agent runs.
Anthropic's API version as set in Sanvaya: 2026-10-21.

**Result:** 14 of 14 checks passed on the last run, after two test mistakes of ours were fixed (see
below). Sanvaya recorded about two cents of spend in all runs together. Anthropic's own usage page is
the authority on what was charged.

| Check | What it showed |
|---|---|
| Models listed | The aliases appear |
| Chat | An answer, with token usage reported |
| System message, `max_tokens` and `stop` | Accepted and answered |
| Streaming | Chunks, a final `[DONE]`, and usage |
| Unknown alias | Refused by Sanvaya, 404 |
| A refusal from Anthropic | Passed on as `upstream_refused`, with no key in it |
| Function tools | The model asked for a tool, and used the result in its answer |
| Embeddings | Refused, as Anthropic has none |
| `temperature` | Refused by Sanvaya before sending, as documented |
| Agent run, no approval needed | Finished in 3 to 4 steps. Its Passport verified and its replay matched |
| Agent run needing approval | Stopped with `approval_pending`, and its Passport verified |
| Spend | A record for each call, with the token counts |
| Keys | No copy of the key in any file the run wrote, including the log, the database and the Passports |

**Two mistakes in our first test, not in Sanvaya.** We sent `stop` with only whitespace, which
Anthropic refuses, and we expected `temperature` to pass, which Sanvaya refuses on purpose. Sanvaya
handled both as designed.

### Not tried

- **Anthropic itself refusing `temperature`.** Sanvaya refuses it first, so what Anthropic does with
  it is not tested. The rule in [CONFIG](CONFIG.md) was written from Anthropic's documentation.
- **Approving a request and resuming** with a live model. The approval needs a person at a
  terminal. The run stopped for it, and the approve and resume steps are tested only with a
  simulated model.
- **Rate limits (429), server errors, retries and fallback, and a stream that fails halfway.**
  These are tested only with simulated failures.
- **Cached tokens, images, long outputs and prompts near the model's limits.**
- **Other Claude models,** including Opus.
- **Many calls at once,** and the exposure and HTTPS modes.

## Gemini: tried on 2026-12-03

Script: [tests/live/gemini_live.py](../tests/live/gemini_live.py). Like the Anthropic one, it is not
part of the test suite or CI. It starts Sanvaya on this machine only, with a hard budget on each
route, and needs `SANVAYA_LIVE=1` and a secrets file with `gemini_key`.

**Models:** `gemini-3.5-flash-lite` for chat and for agent runs, and `gemini-embedding-001` for
embeddings. The key was a free-tier key from Google AI Studio with no billing account. Sanvaya's
prices for the budget guard are placeholders, not Gemini's price list, so the "spend" it recorded
(about 0.03 cents) is not a charge. Google's own usage page is the authority.

**Result:** 14 of 14 checks passed on the last run. **The first run failed 8 of 14** because the
default model in our script, `gemini-2.5-flash-lite`, answered 404, "no longer available to new
users". That was our choice of model, not Sanvaya; Sanvaya passed Google's message on as it should.
The embeddings check passed in that run.

| Check | What it showed |
|---|---|
| Models listed | The aliases appear |
| Chat | An answer, with token usage reported |
| System message, `max_tokens` and `stop` | Accepted and answered |
| `temperature` | Passed on and accepted by Gemini |
| Streaming | Chunks, a final `[DONE]`, and usage |
| Unknown alias | Refused by Sanvaya, 404 |
| A refusal from Gemini (unknown model) | Passed on as `upstream_refused`, with no key in it |
| Function tools | The model asked for a tool, and used the result in its answer |
| Embeddings | Two vectors of 3072 numbers from `batchEmbedContents` |
| Agent run, no approval needed | Finished in 3 steps. Its Passport verified and its replay matched |
| Agent run needing approval | Stopped with `approval_pending`, and its Passport verified |
| Spend | A record for each call, with the token counts |
| Keys | No copy of the key in any file the run wrote (20 files), including the log and the database |

### Gemini: not tried

- **Approving a request and resuming** with a live model, as for Anthropic.
- **Rate limits (429), server errors, retries and fallback, and a stream that fails halfway.**
- **Images, long outputs, other Gemini models, many calls at once, and the paid tier.**
- **Free-tier terms:** Google may use free-tier prompts to improve its products. The test prompts
  were made up.

## OpenAI-compatible servers: Ollama, tried on 2026-12-03

Script: [tests/live/ollama_live.py](../tests/live/ollama_live.py). Not part of the test suite or CI.
It needs an Ollama server already running on this machine and costs nothing. There is no key.

**Server and models:** Ollama 0.40.20 for Windows, run from its zip on 127.0.0.1 only, with
`llama3.2:1b` for chat and `all-minilm` for embeddings. A 1-billion-parameter model is a weak
model; it was chosen to be small, not to be good. Everything was removed after the run.

**Result:** 8 of 8 checks passed: models listed, chat with usage, system message with `max_tokens`,
`temperature` and `stop`, streaming with usage, an unknown alias refused, an unknown model mapped
to `upstream_refused`, a tool call followed by an answer, and embeddings (two vectors of 384
numbers).

**What this does not show.** This is one local server through the `openai_compatible` type. It
says nothing about OpenAI's own API, its errors and rate-limit headers, or other compatible
servers. **No agent run was tried** against it, as the model is too small to judge one.

## Clients

| Client | Version | Against what |
|---|---|---|
| OpenAI Python SDK | 3.60.0 (the version in `uv.lock`) | Sanvaya, over HTTP and over HTTPS, with **simulated** providers |
| `httpx` | 0.28.1 | Sanvaya with **live** Anthropic, Gemini and Ollama, in the scripts above |

**No app, IDE, coding agent or chat interface has been tried**, so none is named in these docs. Do
not assume one works because it speaks the OpenAI format.

## Not tried at all

- **`sanvaya models check`** against any live provider. It is tested only with simulated
  answers. Its request paths come from each provider's documentation.
- **OpenAI itself**, and compatible servers other than Ollama.
- **Any real app or IDE.**
