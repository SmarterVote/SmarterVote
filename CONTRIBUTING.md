# Contributing to Smarter.vote

Thanks for helping improve Smarter.vote. This document covers how to open issues effectively.

## Opening Issues

### Before you open an issue

1. **Search first.** Check [open and closed issues](https://github.com/SmarterVote/SmarterVote/issues?q=is%3Aissue) before submitting. Duplicate issues will be closed without action.
2. **Use the right template.** Pick the template that matches your report - it collects the information needed to act on it quickly.
3. **One issue per topic.** Don't bundle multiple requests or bugs into a single issue. Open separate issues so each can be tracked and closed independently.

### Race requests

You don't need to sponsor or do anything special to request a race - just open an issue using the **Race Request** template. Requests are prioritized based on election timeline, competitiveness, and available data.

Race ID format: `state-office-year`

| Race type   | Example            |
| ----------- | ------------------ |
| U.S. Senate | `ga-senate-2026`   |
| Governor    | `tx-governor-2026` |
| U.S. House  | `ca-house-12-2026` |

### Bug reports

Include:

- What you expected to happen
- What actually happened
- Which page or component is affected
- Any relevant console errors or log output

### Data corrections

If a candidate's position, voting record, or biographical info is wrong or outdated, use the **Missing Candidate Data** template and include a source URL. Unsourced corrections won't be applied.

## What gets closed

- Duplicates of existing open issues
- Issues without enough information to act on
- Requests for races outside the U.S. (not in scope yet)
- Off-topic discussion

## Code contributions

PRs are welcome. For anything beyond a small fix, open an issue first to discuss the approach. The project runs on a single-person budget so changes that increase API or hosting costs need discussion upfront.

### Commit hooks

Install the repository-managed hook once per clone:

```bash
git config core.hooksPath .githooks
```

The hook formats staged Python files with isort and Black, fixes trailing whitespace and final newlines, stages those fixes, and continues the same commit. Secret scanning and file validation remain blocking checks.
