- **The seam's import check counts the repository's own files only.** On a
  machine where agents keep worktrees inside the checkout, the check read
  their copies of the code and failed after a deploy, though CI was green.
