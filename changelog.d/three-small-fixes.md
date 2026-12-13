- **A sentence about teams of people no longer loads the drafting
  guides.** "The two teams are meeting Friday" and "my team's budget" now
  load nothing extra; "Send a Teams message to Ana", "ping her on Teams"
  and "Send a team's message to Ana" still load the Teams guide.
- **A deploy restarts the tool gateway.** When a commit changes the
  code the on-prem model's tool gateway runs, the deploy restarts it,
  checks that it answers and says so in one line. Before, it ran the
  code it started with until someone restarted it by hand.
