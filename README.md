# member-traces

Anonymize your own coding-agent chat traces on your machine and donate them to the Exposure benchmark.

- Secrets that ever appeared in a trace are replaced everywhere, in every form.
- Names, addresses, emails, phone numbers and IDs are replaced by consistent stand-ins.
- Everything else stays. Your original files are never modified.
- Nothing leaves your machine until you approve the upload.

## Use (inside Claude Code)

```
/plugin marketplace add Exposure-AI-Community/member-traces
/plugin install member-traces@exposure-ai
/member-traces:donate
```

## Use (plain terminal, no Claude)

```
python3 -m mt scan      # find secrets and candidates, write nothing outside ~/.local/share/member-traces
python3 -m mt apply     # write the anonymized copy
python3 -m mt verify    # independent check: every known secret and name must be gone
```

Plain Python 3.9+, no dependencies.
