- **The doctor shows settings left at their defaults as info, not warnings.**
  An optional env name that is unset or an optional config file that is
  absent now prints `[ info ]` and counts apart (`N info` on the closing
  line, an `info` count in the JSON and on the setup page), so the
  warnings that need action stand out.
- **The Docker image runs the package versions the host install requires.**
  Eleven packages in the image's lock sat below the floors in
  `requirements.txt`; the lock is regenerated at those floors, and a test
  fails when a floor rises past it.
