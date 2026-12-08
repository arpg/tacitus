- **Your own model reloading is no longer an error.** A server shared
  with other people may swap your model out and take about 3.5 minutes to
  load it back. Tacitus now tells those answers apart from a real outage:
  they never pause your model's work for 15 minutes, one background job
  waits for the load while the others skip without asking, and the
  status light says nothing unless it lasts over 10 minutes. A draft or
  a chat turn that needs the model meanwhile falls back at once, with
  "your own model is loading, about N minutes", and mail kept from hosted
  models stays kept as for any other fallback.
- **The light's line about your own model is clearer.** It reads "Your
  own AI model is not answering", its detail says what the server
  answered (still loading after 10 minutes, the switcher unreachable, the
  connection refused, the key refused), and moving the work to a hosted
  model is a sentence of its own.
- **The mail reader asks for the model you set.** A mail-reading setup
  tuned on an earlier model asked the server for that model on every new
  message, which swapped out the one you set for every other task; it
  now uses the model in your settings.
- **The weekly report counts reloads.** A line gives your model's reloads
  per day, the minutes lost to them and the failures apart from them;
  `remote_llm.py reloads` prints the same numbers.
