# Reference voices

Clips of other voices to use as `convert_to` (the target voice the generated lines come out in).
Each folder's `source.txt` names the dataset, its licence, and the sentences in each clip.

| Clip | Voice | Licence |
|---|---|---|
| `expresso\ex02_default_long.wav` | Expresso ex02, neutral reading, 14.5 s | CC BY-NC 4.0 |
| `expresso\ex04_default_long.wav` | Expresso ex04, neutral reading, 14.0 s | CC BY-NC 4.0 |
| `expresso\ex01_happy.wav` ... `ex04_happy.wav` | Expresso ex01-ex04, short happy demo clips | CC BY-NC 4.0 |
| `vctk\p225.flac` | VCTK p225, Southern England | CC BY 4.0 |
| `vctk\p238.flac` | VCTK p238, Belfast | CC BY 4.0 |
| `vctk\p253.flac` | VCTK p253, Cardiff | CC BY 4.0 |
| `vctk\p294.flac` | VCTK p294, San Francisco | CC BY 4.0 |

Pick one in a project with `convert_to`, a path relative to the project file, e.g.
`../Custom Dialogue/references/expresso/ex04_default_long.wav` (or the full path), or try it first on a few lines
with an audition (the Lines page's Audition voice). Longer clips (10-15 s of calm speech) give a
steadier voice than a 3 s one.

A mod made with an Expresso voice can't be sold or put behind a paywall (non-commercial), and
both licences need the dataset credited, e.g. on the mod page. The audio files are not in git
(downloaded data): only this file and the `source.txt` files are.
