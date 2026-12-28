- **A health alert starts with what is wrong, in plain words.** The alert
  in Slack uses the words of the web chat's status light: what stopped,
  what that means for you, and what to do. The technical detail is one line
  under them. The message that all is well names what is over.
- **In Docker with Slack alone, you hear about it when the assistant
  stops.** The health check now sees a stopped bot on that install too, and
  alerts after 15 minutes. Before, it could look only where the web chat
  runs.
- **A Claude sign-in that Anthropic refuses gives one alert a day until it
  works again.** The alert no longer ends after an hour with a message that
  all is well. It ends when Claude answers, or when you sign in from the
  chat. Where no work is set to Claude, there is no alert.
