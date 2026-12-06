- **The logo no longer turns into a broken image after an update.** While
  Tacitus restarts for an update, the connection in front of it answers
  with an error for a moment. The web app now shows the copy of each file
  it already checked, as it does when the network is down, so a page
  opened in that moment is the app, with its logo. An image that still
  fails loads once more a moment later, and a logo that fails is hidden,
  so the menu shows the name alone.
