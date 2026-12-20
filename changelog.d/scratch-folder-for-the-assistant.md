- **The assistant keeps its scratch files in one folder that the daily
  tidy empties.** Bodies, previews, helper scripts and folders for one
  task now go in `~/.ea/state/scratch/`, and the tidy packs each file 30
  days after its last change (report only until you set it On). Documents
  go in `~/.ea/docs/<project>/`, which the tidy never reads. The tidy's
  daily line and weekly report also count the documents, images and
  scripts left at the top of the state folder from before; it never moves
  or removes them.
