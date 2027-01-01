# The steps of 24dev's workflow

The workflow that runs 24dev in your repo, `.github/workflows/24dev.yml`, loads its
steps from here:

| Step | Runs on | Does |
| --- | --- | --- |
| `ready` | GitHub's machine | Checks that your repo is ready, and pins its required checks when you ask for it |
| `rent` | GitHub's machine | Makes a pass with your own token and asks 24dev for a machine |
| `work` | The rented machine | Starts the runner |
| `end` | GitHub's machine | Tells 24dev that the run is over, so the machine goes back |

Your workflow names each step by its whole commit, so a change here reaches your repo
only once you merge a change to that file. Keep it so: a branch's name in the
commit's place would run whatever comes next, with your tokens.

A person at 24dev approves every change to `main`. The files are written elsewhere,
so pull requests and issues are not read here.

