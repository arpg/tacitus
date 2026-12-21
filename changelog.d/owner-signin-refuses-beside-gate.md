- **Where the Graph gate is installed, the chat's Outlook sign-in never
  takes the owner's own path.** Whether a process asks the gate follows a
  setting meant for tests first; a process with that setting pointed
  elsewhere could have started the sign-in that keeps a token outside the
  gate. Each step of the chat's Outlook sign-in now also checks the gate's
  own mark at its fixed place, and refuses with the gate's step when it is
  there.
