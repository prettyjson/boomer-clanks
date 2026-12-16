# Give them a brain

Your agents come with desks, opinions and calendar blocks. The thinking comes from an AI model that you connect. You only need one of these:

| | Best for | Cost | What leaves your computer |
|---|---|---|---|
| [Claude](#claude) | Work that has to be right | Pennies on Haiku, dollars on Opus | Goes to Anthropic |
| [Ollama](#ollama-free-on-your-own-computer) or [LM Studio](#lm-studio) | Paying nothing, keeping files in the building | Free | Nothing |
| [OpenRouter](#openrouter) | Trying lots of models with one key | Free to expensive | Goes to OpenRouter and whoever runs the model |
| [DeepSeek](#deepseek) | Cheap open source, without running it yourself | Pennies | Goes to DeepSeek |

Whichever you pick, the agents send it the emails and files they're working on. Check that your company is fine with that.

All the commands below are run from the `boomer-clanks` folder. If you haven't installed it yet, [do that first](../README.md#try-it-in-one-minute).

## Claude

**1. Sign in.** With Anthropic's command line tool there's no key to copy. On a Mac:

```bash
brew install anthropics/tap/ant
ant auth login
```

On Linux or Windows, see [how to install it](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart).

If you'd rather use a key, [create one here](https://platform.claude.com/keys/api-keys) and set it:

```bash
export ANTHROPIC_API_KEY=your-key
```

This is a Claude Console account, which is billed separately from a claude.ai subscription. It needs some credit on it.

**2. Open the office.**

```bash
.venv/bin/boomer inbox --model haiku
```

| `--model` | Ten agents, one question | |
|---|---:|---|
| `haiku` | $0.04 | The cheapest |
| `sonnet` | $0.84 | |
| `opus` | $1.69 | The most careful, and what you get if you leave `--model` off |

Those are estimates from [the benchmark](../README.md#does-it-scale). A real job can take more or less.

## Ollama: free, on your own computer

**1. Install [Ollama](https://ollama.com/download)** and open it.

**2. Download a model.** It has to support tools, because that's how agents open spreadsheets. [These ones do](https://ollama.com/search?c=tools).

| Your computer's memory | Try | Download |
|---|---|---|
| 16 GB | `ollama pull qwen3.5` | 7.6 GB |
| 32 GB or more | `ollama pull qwen3.8` | 18 GB |

**3. Give it more room.** On most computers Ollama only lets a model see 4,000 tokens at a time, and an agent's job description alone is longer than that. In Ollama's settings, move the context length slider to 64,000. From a terminal, quit Ollama and run this instead:

```bash
OLLAMA_CONTEXT_LENGTH=64000 ollama serve
```

If you forget, Boomer Clanks tells you before anybody starts work.

**4. Open the office.**

```bash
.venv/bin/boomer inbox --provider ollama --model qwen3.5
```

Agents take turns, because one computer runs one model at a time. Expect it to be slow. They're used to that.

We tried it on a Mac with 16 GB of memory. We asked `qwen3.5` what the sample company spent on catering in Q3, month by month. Linda built the spreadsheet, Gary checked it against the invoices, and the right answer came back nine minutes and 21 AI calls later, for nothing. A model this small takes wrong turns, so look its work over with extra care.

## LM Studio

Load a model that supports tools, with a context length of 64,000, and start the server on its Developer page. Then use the model's name as LM Studio shows it:

```bash
.venv/bin/boomer inbox --provider lmstudio --model openai/gpt-oss-20b
```

If you turned on authentication, put the token in `LM_API_TOKEN`.

## OpenRouter

**1.** [Create a key](https://openrouter.ai/settings/keys) and set it:

```bash
export OPENROUTER_API_KEY=your-key
```

**2.** Pick a model from [the ones that support tools](https://openrouter.ai/models?supported_parameters=tools) and use its full name. Names ending in `:free` cost nothing.

```bash
.venv/bin/boomer inbox --provider openrouter --model deepseek/deepseek-v4.1-flash
```

Boomer Clanks looks up the price, so the budget works. A model that can't use tools is turned away at the door.

## DeepSeek

[Create a key](https://platform.deepseek.com/api_keys), set it, and open the office:

```bash
export DEEPSEEK_API_KEY=your-key
.venv/bin/boomer inbox --provider deepseek
```

You get `deepseek-flash` unless you ask for `--model deepseek-v4-pro`.

## Your own server

Anything that answers in [Claude's Messages format](https://platform.claude.com/docs/en/api/messages) will do. Give its address as the provider. If it needs a key, put it in `BOOMER_API_KEY`.

```bash
.venv/bin/boomer inbox --provider http://localhost:8000 --model your-model
```

On this computer it's counted as free. Anywhere else, add its price to your company file, so that the budget means something:

```yaml
provider: https://models.yourcompany.example
model: your-model
prices:                  # USD per million tokens
  your-model: { input: 0.10, output: 0.50, cache_read: 0.01, cache_write: 0.10 }
```

## Make it stick

`--provider` and `--model` work with `boomer inbox`, `boomer ask` and `boomer run`. To stop typing them, set them once:

```bash
export BOOMER_PROVIDER=ollama BOOMER_MODEL=qwen3.5
```

Or put `provider:` and `model:` in your company file. There, you can also give one person a better brain than the rest, which is how it works in most offices:

```yaml
model: claude-haiku-5-5
agents:
  - id: gary
    model: claude-opus-5-5
```

## If something's wrong

Boomer Clanks asks the model one short question before it opens, and tells you what to fix.

| It says | Do this |
|---|---|
| No Claude credentials found | Sign in, or set your key in the same terminal window |
| Did not accept the API key | Copy the key again. Check there's credit on the account |
| Could not reach Ollama. Is it running? | Open the Ollama app, or run `ollama serve` |
| Has no model called ... | For Ollama, `ollama pull` it first. Otherwise check the spelling |
| Room for 4,096 tokens | Raise the context length, as in step 3 above |

If they open for business but the work is poor, try a bigger model. Small ones lose track of long jobs and make arithmetic slips, and the reviewers are only as sharp as the model they run on.
