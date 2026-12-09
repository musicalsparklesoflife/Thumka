# Thumka: a hands-free, beat-synced party player

Pick the occasion (Wedding, Baraat, Sangeet, Mehendi, Haldi, Engagement, Cocktail, Reception, Birthday, Kids' Birthday, Anniversary, Holi, Navratri/Garba, Ganpati, Lohri, Diwali, New Year's Eve, House Party) and the languages (Hindi, Punjabi, Bhojpuri, Haryanvi, Rajasthani, Gujarati, Marathi, Bengali, Odia, Tamil, Telugu, English). Thumka builds a set of the songs people actually dance to at that kind of event. Change the occasion or languages mid-party and every song after the one already lined up is rebuilt on the spot. Each one starts at its hook and ends on an 8-bar phrase, and the next song comes in on the downbeat. When the set ends, it adds more songs and keeps going.

Nothing is set up by hand. A script (`analyze.py`) does the prep for every song:

| Step | How |
|---|---|
| Find the video | Searches YouTube with yt-dlp and picks the first match that's song-length, can be embedded, and isn't a lyric, remix or slowed version |
| Tempo (BPM) | Uses librosa's beat tracker, then fits one constant beat grid across the whole song (least squares), accurate to about 0.01 BPM |
| Beat 1 | Picks the beat where kick drums and chord changes land most often, then fine-tunes the timing to within a few milliseconds |
| Hook | Picks the 8-bar phrase that is loudest, repeats elsewhere in the song, and starts a new section (the chorus) |
| Safety | Songs whose tempo drifts (live recordings, rubato intros) are flagged. They still play, but with a plain fade instead of a beat-matched mix |

The results go into `library.json`, and the website loads that file automatically.

## How songs are matched to occasions
Every song in `catalogue.txt` has tags. Some are occasions (`baraat sangeet mehendi haldi wedding reception engagement cocktail birthday kids anniversary holi garba ganpati lohri diwali newyear`). Others describe the style (`club retro bhangra folk couple romantic groom bride drinks`).
Each occasion on the site gives weights to those tags. Baraat, for example, scores `baraat`, `bhangra` and `groom` highly and wants energy 5. Anniversary scores `anniversary`, `retro` and `couple`. The set is the best-scoring songs, ordered from warm-up to peak.
- **Themed occasions** (Kids' Birthday, Holi, Garba, Ganpati, Lohri) only play songs tagged for them. When those run out, the list starts again from the top instead of padding with songs that don't fit.
- Songs tagged `drinks` are never played at Kids' Birthday, devotional or family occasions.
- The optional text box adjusts the mix. Words like "90s", "aunties", "go hard", "chill" or "couple" push the set that way.

## Categories
The site shows **All** (every song in `catalogue.txt`, mixed from warm-up to peak) plus the categories in `playlists.txt`: Old Punjabi, Bollywood, Haryanvi, Special Band / Dhol / Naagin Dance, Current Punjabi and Bhangra. Each category plays in the order written.
To add a song: add a line to `catalogue.txt`, then add its title under a category in `playlists.txt`. To make a song start at a set time, add `| hook=108` (seconds) to its catalogue line.

## Editing from the site
- **Reorder:** use the ▲ ▼ buttons in "Tonight's set" to move songs still to come. **Save this order** keeps it for that category.
- **Custom playlists:** "Custom playlists" → New custom playlist → name it and tick songs. It appears next to the categories.
- **Search & add a song:** search your songs or YouTube (needs a YouTube API key in Mix settings), or paste a YouTube link. Then pick a language and any number of categories.
- **Delete a song:** search for it in "Search & add a song" (or find it in the Song library) and tap Delete twice. It's removed from the song list and every category.
- **For every device:** by default these changes are saved in that browser only. Add a GitHub fine-grained token (only this repo, Contents: Read and write) under Mix settings, and the site writes them into `catalogue.txt` and `playlists.txt` here. New songs then get their start time worked out automatically.

## Host (admin) and visitors
- **Visitors** see the player, categories, custom playlists (kept on their own device) and **Search & add a song**. When they add a song or tap **Ask to remove**, a request is sent. Nothing changes until the host approves it.
- **The host** taps **Admin** at the bottom of the page and signs in with the GitHub token. Mix settings, the Song library, Delete buttons and the **Admin: requests** section then appear on that device. Approve or Reject each request there.
- **Request inbox (one-time setup):** create a Google Form with one *Paragraph* question named "Request", link it to a Google Sheet, and publish the Sheet as CSV (File → Share → Publish to web → CSV). In **Admin → Request inbox setup**, paste the form's pre-filled link and the CSV link. The CSV link is public, so requests (song names and any name a visitor types) can be read by anyone who has it.

## Files
- `index.html`: the website
- `catalogue.txt`: the song list. Each line is `language | title | artist | energy 1–5 | era | tags`. **This is the only file you ever edit.** It starts with 191 songs.
- `library.json`: written by the analyser. Don't edit it.
- `analyze.py`, `requirements.txt`: the analyser
- `.github/workflows/analyze.yml`: runs the analyser for free on GitHub

## Set it up once (free, about 10 minutes)
1. Create a new GitHub repository and upload everything in this folder, including the `.github` folder.
2. **Settings → Pages →** Deploy from branch → `main` / root. Your site will be at `https://<you>.github.io/<repo>/`.
3. **Actions →** "Analyse songs" **→ Run workflow.** It takes about a minute per song. When it's done, `library.json` appears and the site is fully automatic.

After that:
- Add a line to `catalogue.txt` and commit. The song is analysed by itself and shows up on the site under its language and occasions.
- Every Monday it re-checks for songs that failed or are missing.
- To correct a song, add a 7th column to its line, for example `| hook=62.5 yt=abcdefghijk bpm=101.2`. Your values always win.
- The categories are only a starter set. Bengali and Odia have one song each, so it's worth adding regional favourites from your own events.

### If the GitHub run fails with "Sign in to confirm you're not a bot"
YouTube sometimes blocks downloads from cloud servers. In that case, run the same script once on your own laptop and push the result:
```
pip install -r requirements.txt      # plus ffmpeg: brew install ffmpeg / winget install ffmpeg
python analyze.py
git add library.json && git commit -m "analysis" && git push
```

## Heads-up on YouTube's terms
To measure the beats, the analyser briefly downloads each song's audio and then deletes it. YouTube's Terms of Service don't allow downloading except through their own features. This is your call to make. Playback on the site itself uses YouTube's official embedded player.

## Limits
- YouTube's player can't change a song's tempo. The set is ordered so neighbouring songs are close in BPM (the % jump is shown in the set list), and blends are kept short. Jumps over about 3% can sound slightly loose.
- Beat detection was checked on test tracks with known answers. Real songs with long dialogue intros, tempo changes or very sparse drums can fool it. Those get flagged and faded instead of mixed, or you can correct them in `catalogue.txt`.
- Phones, especially iPhones, may stop the second player from starting on its own. Use a laptop connected to speakers.
