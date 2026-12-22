# Decisions

The choices that shape the code, and why. The longer design history is in git (before the commit that added this file).

| Topic | Choice | Why |
|---|---|---|
| Two active runs | One limit of 2 for the whole service. The app refuses to start with a higher value. | The problem statement says so. Extra questions wait in a visible queue. |
| Queue order | Users with fewer active runs first, then the oldest question | With only two slots, plain age order lets one user take both |
| Runs that wait for a reply | Do not count as active | Otherwise one unanswered question could block the service for hours |
| One database | Postgres holds data, queue, events, vectors and checkpoints | One thing to run, back up and restore; a finished run, its answer and its notification are saved together |
| Agent framework | Open-source LangGraph inside our worker | Gives checkpoints and pause/resume; queue, limits and events stay our own code |
| Limits in the database | Searches, articles and model cost are reserved before each call | Holds across retries, restarts and parallel steps |
| Failed fetches | Do not use up one of the three articles, but three failures end fetching | A broken page should not cost the user an article, and must not loop forever |
| Shared article collection | All users share articles; runs and answers are private | Wikipedia is public, and reuse saves time and requests |
| 7-day expiry | Articles are fetched again after a week | Keeps answers current; cited passages are copied into the answer |
| Two modes | Fast and Detailed. Fast at first, then the one the user picked last | Most questions need one or two articles; some need a longer search and a review |
| Lookups in stored articles | Code does one per sub-question after every read; the model only chooses search, read or finish | They are cheap, and a model that chose them itself repeated the whole question and used up its turns |
| Up to six sub-questions | More than the three searches of a run | One article often answers several parts, and lookups are not searches |
| Follow-up questions | The first step sees the last 10 answered questions of the chat (the newest two with their answer and its gaps, older ones with their summary) and rewrites the question so it stands alone | One place knows the chat; every fact still needs a passage from this run, and no extra model call is needed |
| Question length | Up to 4,000 characters, in the API and in the form | Pasted texts are common; the form says when a text is too long and never cuts it |
| Pictures | Only the article's own free lead image, loaded from one Wikimedia host | It helps to recognise a source; no extra request, and nothing is generated or searched for |
| Calls of Fast mode | One to plan, one to write; no extra round and no call to pick articles | The extra round took 9 to 17 seconds and helped mostly when the search had missed the obvious article. Now the plan names that article and code checks that it exists. Looking further when evidence is thin is what Detailed is for |
| Citation check in code | Runs on every answer | A model that checks itself misses its own mistakes; code does not cost anything |
| Answer appears at once | No word-by-word streaming of the answer | Unchecked claims should not be shown and then disappear |
| Notifications | Open browser tab first, email otherwise | Reaches the user wherever they are, without a second email for something they already saw |
| Wikipedia access | The official API with plain HTTP, no wrapper library | Search results, page ids and revisions come in one call; fewer dependencies |
| Models | Set by the operator in `config/model-presets.yaml`, with fallbacks | Users should pick speed or depth, not model names |
| Models of Fast mode | A small model with little thinking; Detailed writes with a larger one | It took a run from 18 to 14 seconds on average (four questions, each asked both ways) and the answers still had a source for every fact. The larger model says more, which is what Detailed is for |
| Model answers that are cut off or malformed | One more try with twice the room and no thinking, then the next model | A model's hidden thinking can use up the whole output limit, and asking the same way again fails the same way |
| Research map | Built with SQL from saved answers and saved vectors, newest 50 questions, no model call | It opens at once, costs nothing and shows only what an answer already proved |
| Map overview | Written by a model only when the user presses the button, for the questions they chose, then saved | Opening the map stays free, and an overview of one subject says more than one of everything |
| Email verification | On | Otherwise anyone could sign up with a stranger's address and send them mail |
| Eval judges | Claude Code subagents, not a paid API | Only the app itself costs money during an eval run |
