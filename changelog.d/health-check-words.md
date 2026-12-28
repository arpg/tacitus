- **A health alert starts with what is wrong, in plain words.** The alert
  in Slack starts with a short title for each problem, and with the sentence
  that the web chat's status light has for it. The technical detail, with
  the repair, is one line under them. The message that all is well names what
  is over.
- **In Docker with Slack alone, you hear about it when the assistant
  stops.** The health check now sees a stopped bot on that install too, and
  alerts after 15 minutes. Before, it could look only where the web chat
  runs.
- **A Claude sign-in that Anthropic refuses gives one alert a day until it
  works again.** The alert no longer ends after an hour with a message that
  all is well. It ends when you sign in again, from the chat or at the
  computer, or when Claude answers. Where no work of the assistant is set to
  Claude, a lost Claude sign-in gives no alert. The status light keeps a
  warning.
