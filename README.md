# GitHub Followers

See which GitHub accounts you follow that don’t follow you back, find followers you haven’t followed back, and track changes to your follower list over time.

## Set up

You need Python 3.9 or later and a current browser for the UI. The project uses Python’s standard library.

1. Create a GitHub [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new). Give it the **Followers** account permission. Choose **Read** to review accounts or **Read and write** to follow and unfollow. [GitHub permissions reference](https://docs.github.com/en/rest/users/followers)
2. From the project directory, create your local configuration file.

   ```sh
   cp -n .env.example .env
   ```

3. Open `.env` and put your token after `GITHUB_TOKEN=`. Git ignores `.env`. You can also set `GITHUB_TOKEN` in your environment or enter it when prompted in a terminal.

## Use the browser UI

```sh
python3 github_followers.py ui
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). The home page refreshes both lists when it opens. Choose a section to see profile pictures, filter by username, and select one or more accounts. Review the selected names in the confirmation dialog. The progress bar and account counts update as GitHub confirms each follow or unfollow.

## Use the command line

| Command | What it does |
| --- | --- |
| `python3 github_followers.py check` | Saves a follower snapshot, reports accounts missing since the previous check, and lists accounts you follow that don’t follow back. |
| `python3 github_followers.py history` | Shows when missing followers were last seen, first detected as missing, and seen again. |
| `python3 github_followers.py non-mutual` | Lists accounts you follow that don’t follow back. |
| `python3 github_followers.py non-mutual --user octocat` | Checks a public GitHub profile without a token. |
| `python3 github_followers.py unfollow octocat` | Unfollows one account after checking whether it follows you. |

The first `check` sets the baseline. Run it periodically to narrow the window in which a follower went missing. The SQLite database is at `~/.local/share/github-follower-tracker/followers.sqlite3` by default, or under `$XDG_DATA_HOME` when set. To use a different file, pass `--db` before the command.

```sh
python3 github_followers.py --db ./followers.sqlite3 check
```
