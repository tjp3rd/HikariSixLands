# START HERE: the 30Tics how-to library

This is the living instruction book for the 30Tics pipeline: how things are done, who does them, and what needs LEO's yes. It is written for people first (LEO and future collaborators); the bots use the same pages.

## What it is
- One short page per procedure in `pages/`. Each page has a purpose, when to use it, numbered steps, checks and gotchas, plus a dated change log.
- Pages change when the work changes: whoever changes how something is done updates its page in the same step (see README.md).
- Pages marked **draft** are unconfirmed; **active** are in use; **superseded** are kept for history.

## How to search (any wording works)
```
python3 scripts/howto.py search "how do I save a file"
python3 scripts/howto.py search "who does subtitles"
python3 scripts/howto.py search "directions for posting"
python3 scripts/howto.py search list
python3 scripts/howto.py show <page-name>
```
Words like how to, how do I, directions, instructions, steps, guide, procedure, process, walkthrough, tutorial, help with, where is, what's the process, explain, show me, can I, who does are ignored, so just say what you want. Synonyms work (video = clip = footage; image = still = picture; post = publish = tweet = upload; approve = sign off = green light; bot = agent = assistant) and small typos are forgiven. You can also browse INDEX.md, which groups every page by topic.

## The 10 most useful pages
1. [Get approval from LEO](pages/get-approval-from-leo.md): what needs his yes and how to ask.
2. [What IGS Level 1 and Level 2 mean](pages/igs-levels-explained.md)
3. [Bot directory: which bot does what](pages/bot-directory-who-does-what.md)
4. [Ask a bot for something](pages/how-to-ask-a-bot-for-something.md)
5. [Save a bot output](pages/save-bot-outputs.md) and [Find a file](pages/find-a-file.md)
6. [Cold open pipeline from start to finish](pages/cold-open-pipeline-overview.md)
7. [Social posting flow: draft to published](pages/social-posting-flow.md)
8. [Use a plugin under the free-only rule](pages/an internal page that is not published.md)
9. [Log a like or dislike](pages/log-likes-and-dislikes.md)
10. [How the GitHub repo and pull requests work](pages/github-repo-and-pull-request-flow.md)

## Three rules to remember
- Only LEO's own words approve anything. Bots never post, send, upload, spend or create routines on their own.
- If you are unsure, ask. Never guess ([page](pages/ask-dont-guess.md)).
- Update the page when you change the process ([page](pages/add-or-update-a-howto.md)).
