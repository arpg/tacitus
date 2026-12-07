- **Nothing on the screen collides, and every popover lets go.** The
  conversation's header is opaque, so a message scrolling under it never
  shows through its words. Earlier hangs from the header with its search
  field and filters whole, only its list scrolling, and it and the
  project tag's list dim the rest of the screen. The picked project's
  colour is the only filled chip and always in view; More stays at the
  end of the colours. A click or tap outside any popover, menu or dialog
  closes it, so does Escape and opening another, and the focus goes back
  to the button that opened it; on a phone a sheet closes with a tap on
  the dim or a swipe down. A colour's menu fits a phone on its side. The
  layout is checked as geometry at every window size and in every state
  in the browser tests.
