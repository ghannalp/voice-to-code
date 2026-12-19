Do the task above in the current git repository (a fresh clone; work directly on the files).
- Make the smallest complete change that fulfils the task, following the existing style and language of the project.
- Do not run git commit, git push or anything that touches the network: the worker commits and pushes after the
  user approves.
- Do not add secrets, tokens or personal data to any file.
- Run the project's tests if there are any and they are quick.

When you are done, answer with a final JSON object only, with these fields:
- "summary_tr": a spoken summary in Turkish, 1 to 2 short sentences, no Markdown, no lists, no code, no URLs.
- "commit_message": a concise English commit message (imperative mood, under 72 characters for the first line).
