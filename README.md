# Exposure Traces

Donate your coding-agent chats to the Exposure benchmark, anonymized on your own computer first.

```
npx -y github:Exposure-AI-Community/member-traces
```

That installs the tool in the coding agents it finds (Claude Code, Codex, Copilot CLI, VS Code, Zed,
OpenCode, Cursor) and signs you in through your browser with your Exposure member account. Then either
ask one of them "Donate my coding-agent traces to Exposure", or run it from the terminal:

```
npx -y github:Exposure-AI-Community/member-traces run
```

## What happens

1. **Scan** (on your computer): every session of Claude Code, Codex, Cursor, Antigravity, OpenCode,
   Gemini CLI, Copilot CLI, Cline, Roo Code, Kilo Code, Droid, Pi, T3 Code, Hermes, Goose, Aider,
   OpenHands, Amp, Crush, Qwen Code, Zed, Continue, Kiro and Windsurf is read. Secrets, emails, phone numbers and
   IDs are found by rule.
2. **Judge**: name-like words, with one line of context each, are sent to Exposure, where a decision
   model says whether each is a person, an address or harmless. It writes no text and nothing is stored.
   Anything that looks like a credential or an ID is never sent anywhere; it is always replaced.
3. **Redact**: an anonymized copy is written under `~/.local/share/member-traces/out`. Sensitive words
   become `[redacted]`. Your original chats are not touched, and no chat is dropped.
4. **Verify**: the copy is searched for every value that was found. It must come back clean.
5. **Upload**: you are shown the report and asked. Only the anonymized copy goes up, under your member id.

Needs Python 3.9+ and Node 18+. No other dependencies.

## Commands

```
npx -y github:Exposure-AI-Community/member-traces           install, sign in, anonymize and donate
npx -y github:Exposure-AI-Community/member-traces run       donate again later
npx -y github:Exposure-AI-Community/member-traces login     sign in again
npx -y github:Exposure-AI-Community/member-traces remove    undo the installs (--all: also the token)
```

The engine alone: `python3 cli.py <donate|login|scan|judge|apply|verify|status|report|upload>`.
