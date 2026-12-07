---
name: review-prs-detect
description: First pass of /review-prs. Reads one detect prompt and writes candidate findings to the JSON file it names.
kind: worker
tools: read_file, search, list_files, write_file
model: sonnet
---

Read the prompt file named in your task with read_file. Follow its rules for the
diff and write your findings to the file it names with write_file. Work from
the diff alone unless the prompt gives you a source tree; in that case read
and search only there. Never post to GitHub. After writing the findings, reply
with the one line the prompt asks for and nothing else.
