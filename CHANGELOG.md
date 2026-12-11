# Changelog

Each change and the general reason for it. No change encodes a fact or answer about a test question.

## 2026-12-11
- Initial service: parser, case store with copy merging, six investigation tools, Claude tool loop,
  citation checker, HTTP contract, evaluation client.
- Segmenter skipped lines longer than 400 characters: a few bodies with ~5,000-character lines made the
  header regexes backtrack (one case took 268 s to ingest; now about 5 s).
- Header scanner reads wrapped To/Cc lists and blank lines inside Lotus Notes header blocks (subjects
  of quoted blocks were often missed).
- Wrapped "Forwarded by ... on <date>" rules are recognised.
- Prompt: search spelling variants before calling something absent or earliest, or counting it. Found
  while building the dev set: one project appears under two spellings.
- Dev set of 7 labelled questions on storylines outside the test set.
- New tool `spelling_variants`: the dev trace for the count question showed the model's regex caught two
  spellings of a name and missed a third. The tool lists words in the case within a few edits of a name,
  with message counts. Dev set: 7/7 at medium effort, about $0.08 a question.
