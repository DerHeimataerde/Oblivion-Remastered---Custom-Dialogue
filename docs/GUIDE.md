# Custom Dialogue: the full guide

The [README](../README.md) is the short version: what the tool does, what you need and a quick
start. This guide has every step, setting and log line.

`tools\npc_voice.py` gives one NPC in Oblivion Remastered their own voice. It covers two kinds
of line:
- **Game Dialogue**, the stock lines the NPC speaks: greetings, goodbyes, persuasion, services, rumors, combat and
  crime barks. Other NPCs of the same race and sex keep the stock voice.
- **Modded Dialogue**, the NPC's own lines: the new dialogue in the plugin that adds them, for example a
  follower's talk.

You make the recordings, with any voice tool or a voice actor. The tool joins them to the NPC:
- writes the add-on plugin that the stock lines need;
- makes every Unreal and Wwise asset the game needs;
- matches each line to a stock line's loudness;
- packs it all as a mod folder ready for MO2.

You can drive it from a web page on your PC, or from the command line.

- [Part 1: How to use it](#part-1-how-to-use-it)
- [Part 2: How it works](#part-2-how-it-works)

---

# Part 1: How to use it

This part goes from nothing to a released mod, in order. The two "Before you start" sections are
done once; steps 1 to 9 are the same for every NPC. The web page does every step for you; the
command line does the same with one command per step.

## What you end up with

A mod folder in MO2 layout, ready to install or zip:
- `Data\<output_plugin>`: an add-on plugin, only when you voice stock lines. Its masters are
  `Oblivion.esm` and the NPC's plugin. Or, with `copies_plugin` `npc`, `Data\<NPC's plugin>`:
  the NPC mod's plugin with the copied lines added, in place of the original (see step 1).
- `Data\SyncMap\*.ini`: which line plays which audio.
- `Data\Sound\Voice\...\*.mp3`: a short timing file per line, which the dialogue engine reads
  for the line's length.
- `Paks\~mods\...`: the audio, and the dialogue, event and face assets.

**To play it**, the player needs:
- [UE4SS for Oblivion Remastered](https://www.nexusmods.com/oblivionremastered/mods/32).
- [UE4SS TesSyncMapInjector](https://www.nexusmods.com/oblivionremastered/mods/1272), which
  reads the `Data\SyncMap\*.ini` files that link a line to its audio.
- The NPC's mod.

## The easy way: the web page

With Python installed (below), double-click `Start Custom Dialogue.bat` in the tool's folder, or
run this there. It takes no files: you open or make your project in the page.

```
python -I tools\npc_voice_ui.py
```

It opens a page in your browser with everything in this part, in tabs:
- **Setup**: what's found and what's missing. Choose **Portable** or **Installed** and the
  folder to install into, then **Install missing tools** gets the rest (it runs `setup_tools.py`,
  below; the page server logs `UI_SETUP_CHOICE dir=... mode=...`), and **Install CosyVoice** adds
  the optional voice generator the same way. Nothing is installed until both are chosen.
- **Project**: the settings of step 1 as a form, with help. Only what is yours to decide is
  on it. The plan and the folders the tool writes are in the project's folder, and the
  masters are worked out from `npc_plugin`. The **Where things go** card lists them (read
  only, with Open buttons). The `npc` field lists the NPCs of `npc_plugin` to choose from. The
  voice the lines replace is read from the NPC's race and shown there too. **Output** says where
  the build goes: `build_to` `project` (the project's `output` folder) or `folder` (straight
  into `mod_dir`, e.g. a folder in MO2's `mods`). The rarely needed settings (game folder,
  programs) are in the closed **Advanced** groups. For a stock NPC (`npc_plugin` Oblivion.esm)
  `copies_plugin` is fixed to `new`: the game's own file can't be replaced. The audio settings share one **Audio**
  box: a part for stock lines, one for own lines, one for both. A setting your other choices
  make unused is greyed out with the reason, e.g. `output_plugin` with `copies_plugin` `npc`, or
  `convert_to` when every line is recorded; its value is kept for when it is used again. **Open…** opens a project file.
  **New…** opens a short form for a new NPC:
  - **NPC name**, e.g. `Stella Castenier`. It only names what you build: `output_plugin`
    (`Stella Castenier Voice.esp`), `prefix` (`StellaCaVO`) and `container`
    (`StellaCastenierVoice`). The form shows them as you type; change any of them on the
    Project tab before the first build.
  - **Folder**: a working folder of its own, such as `D:\VoiceProjects\Stella Castenier`
    (typed, or chosen with **Browse…**; a folder that doesn't exist yet is made). Not the NPC
    mod's folder: the NPC's `.esp` is picked afterwards in `npc_plugin`. If the folder looks like
    a mod's or the game's, the form says so and asks before making the project there.
  - **Project file**: filled in from the name (`stella-castenier.json`).

  The page asks nothing in browser pop-ups: warnings (the game running when you build, the
  CosyVoice download) appear in the page with their buttons, and a run saves the project first.
- **Steps**: steps 2 to 8, each with **Run** and its last result. The Plan card's **Review the
  lines** lists every planned line's text by topic (copies, then own lines), with the words each
  is said with where they differ (step 3); search it, show copies or own lines only, or only the
  lines with stage directions; a line's key opens it on the Lines tab. It reads the plan file
  (logs `UI_REVIEW lines=N copies=C own=O topics=T with_directions=D edited=E`). While one runs, its card shows
  the line it is on and the steps still to run say *waiting*; the full log is at the bottom
  (**show**). **Run every step after the plan** runs steps 3 to 8 in order (leaving out step 5's
  generation when nothing is set to be generated) and stops at the first that fails; the line
  under it names the steps it runs. A long step shows a progress bar on its card: what it is
  doing, how many of how many, the speed and the time left, and how long since its last log line
  ("quiet for ..." after 20 s: an external tool such as repak or retoc can be quiet for a minute;
  a counted bar waiting between counts shows a moving sheen). The bar comes from the step's
  `PROGRESS phase=... done=N total=T what=...` lines (at most one a second, in its log too;
  `total=0` is a phase with no count): plan (reading the game files, then topics), audio
  (unpacking, decoding), generate, check (measuring), lipsync (training, lines), build (audio,
  lines, packing).
  Each card also says what its files show, whatever the log says: *Found: 50 of 50 stock
  recordings fetched*, *Not finished: 20 of 50 ...* (stopped, failed, or the page closed while
  it ran: its button reads **Resume**, and **Resume from <step>** at the top runs from the first
  such step on), or *Out of date* (it finished before the plan was made again). The page server
  logs `UI_STEP_STATE step=... state=done|incomplete|stale|not_run done=N total=T` when a
  step's state changes. See "Stopping and carrying on" below.
- **Lines**: every line of the plan, with **▶ line** (its audio, as the build uses it: the sample
  selected for use, or its conversion; before that is converted, the selected sample as it is;
  `UI_PLAY_LINE key= file= ...` says which),
  **▶ stock** (the game's recording of a copy) or **▶ template** (for an own line: the stock line
  it is built on, its emotion, timing and mouth movement, with other words), **✎ words** (the
  words it is said with, step 3) and **samples**.
  Above the table:
  - **Target voice**: the project's `convert_to`, changed and saved here (**▶** plays it). The
    server logs `UI_TARGET_VOICE convert_to=... was=...`.
  - **Made by**: the **project default**, how copies and own lines get their audio (`copies_audio`,
    `own_audio`): convert, speak or record, as on the Project page. Set to convert, each kind shows
    its **source** beside it (`copies_source`, `own_source`), and own lines converted from a voice
    show a **Source voice** row (`source_voice`: Browse, ▶, Save). Each change is saved at once
    (`UI_PROJECT_SAVE`).
  - **Recordings** (`recordings`, the Project page's *Recordings* section): what a line set to
    convert or speak does with a recording of its own in the recordings folder (a line set to
    record always uses its recording as it is):
    - *don't use them* (`ignore`, the default): the line is generated; the recording is one of its
      samples, used only if you pick it. A file dropped on the page is kept that way
      (`UI_RECORDING_NOT_USED`).
    - *use as is* (`as_is`): the recording is the line's audio (`GEN_SKIP key=... reason=has_recording`).
    - *convert into the target voice* (`convert`): `generate` converts the recording (your words,
      timing and acting) into the target voice: `GEN_OK ... source=sample sample=recording`, kept as
      the sample `conv-recording-to-<voice>`.

    Lines without a recording are generated either way. A line whose sample you picked is made
    from that sample instead. Under each line the Audio
    column says what it gets: *project default: stock voice → target voice*, or *your pick: ...*.
  - Lines made in another voice, and lines that need converting (not made yet, or their chosen
    sample changed since), are counted in a box with **Show them** and **Make them in <voice>**
    (Make the audio, on the Steps page; with `--remake-other-voice` for the other-voice lines).
  - **Audition voice**: a voice clip to try (**▶** plays it). A line's samples panel speaks the
    line in it; **Use as target** makes it the target voice.

  **samples** opens a panel under the line: everything the line can be made from.
  - **New sample**: **stock voice** (the stock voice says the line's words: CosyVoice copies the
    voice and acting of the line's stock recording, or of its template for an own line),
    **target voice** and **audition voice** (the line spoken straight in that clip's voice),
    **● record** (your microphone) and **upload** (a file of the line, in any voice). Made ones
    run the `sample` command for that line (a bar fills under the panel, with **log** and
    **Stop**); recorded and uploaded ones are saved in `<work_dir>\samples\<file_key>\` and
    chosen at once (`UI_SAMPLE_SAVED`, `UI_CHOICE`): as they are when the line's way is record,
    else to be converted.
  - The **radio button** on each entry picks the one the line uses (the build's audio); that one
    reads *in use*. An original sample picked this way is used as it is.
  - Each original sample has **▶** and **convert → <target voice>**: CosyVoice turns it into the
    target voice (keeping its words, timing and acting), and the line uses the conversion.
  - **Each conversion is an entry of its own**, under the sample it was made from (*↳ converted
    into <voice>*, kept as `conv-<sample>-to-<voice>`), with **▶**, its radio button and **×**.
    Converting another sample, or into another voice, adds an entry and keeps the earlier ones,
    so you can compare them and pick. A line converted before conversions were kept shows one
    *converted* entry instead.
  - **clean up** (on each sample but a cleaned one) makes a cleaned-up copy as a new entry
    under it (*↳ cleaned up*, kept as `clean-<sample>.wav`), to pick or convert like any other:
    rumble under 80 Hz taken out, steady background noise lowered (`afftdn`), clicks taken out
    (`adeclick`), **pops** silenced, and the silence before and after the speech cut, or padded, to
    what this voice's stock recordings have (see Step 5, *Silence*). A pop is a short low thump
    (under 50 ms, mostly below 400 Hz) set apart from the speech (60 ms or more) before or after it:
    a breath on the microphone, or a plosive that conversion turned into a thump. A real consonant
    there (the t of "rot.") is mostly high, so it stays. The original stays. It logs
    `UI_CLEAN_OK key= sample= lead_s=<before>-><after> tail_s=<before>-><after> seconds=<before>-><after>
    pops=<n>@<start>-<end>`; the page shows the same numbers.
  - **▶ at the build's loudness** (beside **Reload**) plays **▶ line** and the samples' **▶** at the
    loudness the build gives the line: its stock recording's (see *Loudness*). It is only for
    listening: the build does this anyway. Logs `UI_NORMALISED key= sample= target_lufs=
    before_lufs= after_lufs= limited_db=` (or `skipped=no_target` before the `audio` step has
    measured the stock line); the copy is kept in `<work_dir>\preview\` until the sample changes.
  - A chosen sample not converted yet reads *chosen: needs converting*. The game's recording
    (copies), your recording in the recordings folder and your take in the takes folder are
    samples too.
  - **×** deletes a sample made here: a first click turns it into *delete?*, a second within 3 s
    deletes it (`UI_CLEARED key=... which=sample voice=<name> files=N`). Your recording in the
    recordings folder is moved aside into `_replaced\<time>\` beside it instead (`UI_REPLACED`).
    The game's recording and your takes have no ×. If it was the chosen one, the line goes back to the
    project default (`UI_CHOICE key=... reset`). Deleting the conversion the line uses deletes the
    line's converted audio too.
  - **use project default (...)** (shown when you picked a sample) forgets the pick
    (`UI_CHOICE key=... reset (the project default for its kind)`); the brackets say what the line
    then gets. With record that is your recording; with convert or speak the generated audio, or
    for a line with a recording what **Recordings** says (as it is, or converted). The line's
    generated file still holds the picked sample's conversion at that point: if the default's own
    sample was converted into the target voice before (its `conv-<sample>-to-<voice>` entry), that
    is put back as the line's audio (`UI_LINE_AUDIO_RESTORED key= sample= from= was=`; also when the
    project is saved, and by `generate`, `LINE_AUDIO_RESTORED`); if not, the line has no audio until
    it is converted again (*needs converting*), never the other sample's.

  Every choice is logged by the page server (`UI_CHOICE key=... sample=<name> use=convert|as_is`)
  and kept in `<plan>-choices.json` beside the plan. The Audio column says what the line uses
  (*as is: ...* or *converted: ... → <voice>*); filters show the lines that need converting or have a
  sample chosen, as well as what's missing, made in another voice, or far from the stock length.
  Files dropped on the page, named `<file_key>.<ext>`, go to your first recordings folder (an
  earlier file of the line is moved to `_replaced\<time>\`) and are used as they are: for a line
  made another way, the recording is picked for it (`UI_CHOICE key=... sample=recording use=as_is`).
- **Release**: open the mod folder, make the zip, and what to check in game. With Mod Organizer 2
  installed for the game (found above the NPC's plugin or another project path, by MO2's nxm link
  handler, or among its instances), **Install in MO2's mods** copies the built mod to
  `mods\<output_plugin's name>`: over the old files in place (MO2 unticks a plugin that disappears),
  unchanged ones skipped, files an earlier install put there and the build no longer has removed
  (never a plugin). It refuses while the game runs, asks before writing into a folder that holds other
  files, and refuses one holding the build's files in other folders (both would load). Then refresh MO2
  (F5) and tick the mod, below the NPC's mod. Logs `UI_MO2 found=`, `UI_MO2_INSTALL dest= copied=
  unchanged= removed=` or `UI_MO2_INSTALL_REFUSED reason=`; the installed files are listed in the work
  folder's `mo2-install.json`.

Each page ends with a **Next** button to the next one (on the Project page it saves first).

The page works only on this PC (it listens on 127.0.0.1) and only with the key in the address
it opens: keep using that address, and keep the window it runs in open. Each step's output is
also kept in `<work_dir>\logs\<command>.log`; the window logs `UI_*` lines (`UI_UPLOAD`,
`UI_JOB_END ... exit=0`). Options: `--port` picks another port (default 8765),
`--no-browser` only prints the address. The page lists your recent projects to open again.

## Before you start: install the tools (once)

**The tool is portable.** Copy or move its folder anywhere. What it downloads, and the caches of
the programs it runs (pip, Hugging Face, ModelScope, torch, uv), stay in its `cache\` folder, and
the page's list of recent projects in its `settings\` folder; it puts nothing anywhere else by
itself. (A cache variable you have set yourself, such as `HF_HOME`, is left as it is.) Installing
the programs it needs is the one thing that can reach outside, and only where and how you say:

- **Portable**: everything in the folder you choose (default the tool's `bin` folder) and nothing
  anywhere else on the PC. UAssetGUI runs in its portable mode, with its mappings in a `Data`
  folder beside it; numpy goes in `<folder>\pylib-cpXY`; CosyVoice gets its own Python (from uv)
  in `<folder>\python`. Delete the folder and it's all gone.
- **Installed**: the programs in the folder you choose (default `%LOCALAPPDATA%\Programs\NPC Voice
  tools`), and their folders added to your user PATH, so other tools find them too
  (`SETUP_PATH_ADDED folder=...`); UAssetGUI keeps its mappings in its usual place,
  `%LOCALAPPDATA%\UAssetGUI`; numpy goes into your Python; CosyVoice's environment uses your
  Python 3.10/3.11 (else uv's, in `<folder>\python`).

Setup remembers the folders it installed into (`settings\setup.json`) and looks there for the
programs.

1. **Python 3.10 or later**, from [python.org](https://www.python.org/downloads/). Tick "Add
   python.exe to PATH" in the installer.
2. **Everything else**: run the setup (or press **Install missing tools** on the page's Setup
   tab):

   ```
   python -I tools\setup_tools.py
   ```

   It looks for each program in the project's settings, in the tool's `bin` folder, in the folders
   it installed into before, in `C:\Tools` and on PATH. For the ones it doesn't find it asks
   portable or installed (above) and which folder, then downloads them from each program's own
   releases (`SETUP_CHOICE dir=... mode=...`). It also installs numpy (for mouth movement, step
   7). It logs `SETUP_FOUND`, `SETUP_INSTALLED` or `SETUP_NEEDS` per item and ends with
   `SETUP_DONE missing=none` when everything is there. `--check` only reports; `--dir <folder>
   --mode portable|installed` answers the two questions, and `--yes` the "install?" one;
   `--cosyvoice` also installs CosyVoice (item 6). Without a folder and a way (and nobody at the
   window to ask), it installs nothing: `SETUP_NEEDS name=install_choice`.

   The commands find the programs by themselves the same way, and log `TOOLS_DETECTED` for those
   they found: you don't have to put program paths in the project file.

   What it installs, if you'd rather do it by hand (unpack each anywhere and give its path in the
   project file, or put it in `C:\Tools\<name>\`):

| Program | Get it from | Used for |
|---|---|---|
| ffmpeg | [github.com/BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds/releases) (a `win64-gpl` build: it has libmp3lame and libopus) | reading your audio, loudness matching, Opus and MP3 encoding |
| repak | [github.com/trumank/repak](https://github.com/trumank/repak/releases) | reading the game pak, packing the voice pak |
| retoc | [github.com/trumank/retoc](https://github.com/trumank/retoc/releases) | reading stock Unreal assets, packing the IoStore container |
| UAssetGUI | [github.com/atenfyr/UAssetGUI](https://github.com/atenfyr/UAssetGUI/releases) | editing the Unreal assets as JSON |
| vgmstream | [vgmstream.org](https://vgmstream.org/) (the command-line build, `vgmstream-cli.exe`) | decoding the stock recordings, for the loudness, length and lip sync references |
| numpy | `python -m pip install numpy`, into Python's own folder: the commands run Python with `-I`, which ignores `pip install --user` | mouth movement (step 7) |

   repak and retoc fetch the Oodle library they need (`oo2core_9_win64.dll`) themselves on
   first use. The audio step reads the stock banks and recordings straight out of the game pak
   with that same library from repak's folder, about 2 ms a file
   (`AUDIO_UNPACK method=pak_reader files=N seconds=S`); `repak unpack` takes about a second for
   each file named, so it is used only when the pak can't be read that way
   (`AUDIO_UNPACK method=repak reason=...`).

3. **.NET 8 Desktop Runtime**, for UAssetGUI, from
   [dotnet.microsoft.com](https://dotnet.microsoft.com/download/dotnet/8.0) (x64). Setup checks
   for it (`SETUP_NEEDS name=dotnet8` when it's missing).
4. **The mappings file for UAssetGUI.** The game's cooked assets can only be read with its type
   layout, a `.usmap` file. The tool asks UAssetGUI for the mappings named `OblivionRemastered`,
   so the file must be exactly `Data\Mappings\OblivionRemastered.usmap` beside a portable
   UAssetGUI (one with a `Data\config.json` mentioning UAssetGUI, as portable setup makes), or else:

   ```
   %LOCALAPPDATA%\UAssetGUI\Mappings\OblivionRemastered.usmap
   ```

   The Setup tab shows which.

   To make it: with UE4SS installed, start the game, load a save and press **Ctrl+Numpad 6**
   (UE4SS's "dump .usmap" key). UE4SS writes `Mappings.usmap` under the game's
   `OblivionRemastered\Binaries\Win64` folder (in it, or in its `ue4ss` folder). Run setup
   again: it copies it to the path above (`SETUP_INSTALLED name=mappings`). Into
   `%LOCALAPPDATA%` only when you chose Installed (or said yes when asked); otherwise it logs
   `SETUP_NEEDS name=mappings_copy from=... to=...`. Make a new one after a game update.
5. **The game**: setup and the commands find a Steam or Xbox app install by themselves; for
   another place, give `game_dir` in the project file.
6. **Optional: CosyVoice 3**, to generate the voice instead of recording it (see
   [Generating the audio with CosyVoice 3](#generating-the-audio-with-cosyvoice-3)):
   `python -I tools\setup_tools.py --cosyvoice`, or **Install CosyVoice** on the page. It
   downloads CosyVoice's source (at the version this tool was tested with), makes it a Python
   3.11 environment (portable: from [uv](https://github.com/astral-sh/uv), its Python kept in
   `<folder>\python`; installed: from the `py` launcher's Python 3.10/3.11, else uv's), installs
   its packages, and fetches the `Fun-CosyVoice3-0.5B` model: about 12 GB in all, into
   `<folder>\CosyVoice`. Its downloads and caches go in the tool's `cache\` folder, when it is
   installed and each time it runs. An NVIDIA graphics card
   makes it about 5-10 s a line; without one it runs on the processor, slowly. If it stops,
   run it again: it carries on.

Keep the project somewhere of its own, outside the tool's folder. A layout that works:

```
D:\VoiceProjects\MyFollower\
  my-npc.json            the project file (step 1)
  voice-plan.json        the plan (step 2): keep it, it holds the form ids
  voice-plan-lines.csv   the script (step 2; its spoken column: the words to say, step 3)
  voice-plan-spoken.json the words of lines whose text has stage directions, and your edits (step 3)
  voice-plan-choices.json each line's chosen sample, from the Lines page (step 5)
  recordings\            your audio (step 5)
  takes\                 your takes to convert (step 5, optional)
  work\                  scratch: caches, staging, generated audio, logs
  output\                the built mod (step 8): Data and Paks
  release\               the release zips (the page's Release tab)
```

This layout is the default: a project file that doesn't name `plan`, `work_dir`, `audio_dir` or
`takes_dir` uses these names beside it. The build goes into `output` unless `build_to` is
`folder`: then into `mod_dir`, for example a folder in MO2's `mods`, to build straight into MO2.

The project file, the plan and your recordings are your sources: back them up. The work folder
can be deleted at any time and is remade (slowly); generated audio in it is made again too.

## Before you start: find your NPC's facts

- **The NPC's plugin**, for example `MyFollower.esp`. Any copy will do, for example the one in
  its MO2 mod folder: the tool only reads it.
- **The NPC**: their editor id, for example `MyFollower` (the page lists the plugin's NPCs to
  choose from). In [xEdit](https://www.nexusmods.com/oblivion/mods/11536) it is the EditorID
  under *Non-Player Character*; the last six digits of the FormID (`000ABC` of `05000ABC`)
  work too. A stock NPC: `Oblivion.esm` as the NPC plugin and the NPC's editor id.
- **The NPC mod's SyncMap**, if it has one: `Data\SyncMap\<plugin name>.ini` in its mod
  folder. You need it if you voice the NPC's own lines (`npc_syncmap`).
- **Which lines to voice:** stock lines (greetings, barter, combat barks ...), the NPC's own
  lines, or both. See step 2.
- **The voice** needs nothing from you. `plan` takes it from the NPC's race and sex and logs it:
  `PLAN_VOICE voice=breton_f voice_folder=Breton/F event_folder=breton/f (from the NPC record)`.
  Only an NPC of a custom race needs the voice settings (step 1): the stock voice they should
  replace.

## The steps at a glance

```
1. project file   settings for your NPC, written once
2. plan           pick the lines your NPC says              -> plan .json + script .csv
3. spoken         the words to say: the text without stage directions -> <plan>-spoken.json
4. audio          fetch the stock recordings (references)
5. make the audio record it, or generate it (CosyVoice)      -> your audio folder
6. check          what's missing, what's too long or short
7. lipsync        mouth movement for the new audio (optional, needs numpy)
8. build          plugin + paks + SyncMap + timing MP3s     -> your mod folder
9. install and test in game
```

Open a terminal (PowerShell or Command Prompt) in the tool's folder and run the
commands there, or give the full path to `tools\npc_voice.py`. Every command prints what it did
and ends with a `*_DONE` line (`CHECK_DONE` for `check`). For a first try, plan a handful of
lines (step 2) and take them all the way to the game before you record hundreds.

**Stopping and carrying on.** Every long step can be stopped (the page's **Stop**, or closing
the window) and run again: it keeps what it finished and does the rest.
- `audio` keeps the recordings it decoded and the files it took out of the pak
  (`<work_dir>\extract\unpacked.json`), and their measurements
  (`<work_dir>\stock\measured.json`): `AUDIO_RESUME recordings_found=N of T ...`.
- `generate` keeps the lines it made (`--force` makes them again): `GEN_RESUME already_made=N
  to_make=M`. A line is written under a temporary name and renamed when whole, so a stopped run
  never leaves half a line that looks done.
- `lipsync` keeps each line whose audio, stock animation and model are unchanged
  (`<work_dir>\lipsync\cache.json`): `LIPSYNC_RESUME cached_lines=N`, and `kept=` in
  `LIPSYNC_DONE`.
- `build` keeps each line built from the same plan entry, audio, lip sync and mod folder, with
  every file it wrote still there (`<work_dir>\assets\built.json`): `ASSET_RESUME kept=N
  to_build=M removed=R`, `ASSET_KEPT ...` per kept line. A line whose inputs changed is built
  again and its old files removed. The paks are packed from all lines each time.
- `plan`, `spoken` and `check` are quick, so they just run again.

## Step 1: Write a project file

The project file holds every setting, so each command stays short. Copy this example into a new
file, for example `my-npc.json`, and change the values. Relative paths are relative to the
project file. Any setting can also be given on the command line, and the command line wins.
Keys starting with `_` are ignored, so you can use them for notes. In JSON, write paths with `/`
(or `\\`).

```json
{
  "game_dir": "D:/Program Files/Steam/steamapps/common/Oblivion Remastered",
  "npc_plugin": "D:/Mods/MyFollower/Data/MyFollower.esp",
  "npc": "MyFollower",
  "output_plugin": "MyFollower Voice.esp",
  "prefix": "MyFolVO",
  "container": "MyFollowerVoice",

  "dial_types": ["Topic", "Combat", "Persuasion", "Detection", "Service", "Misc"],
  "topics": ["HELLO", "GOODBYE", "INFOGENERAL"],
  "own_lines": true,
  "npc_syncmap": "D:/Mods/MyFollower/Data/SyncMap/MyFollower.ini",

  "copies_audio": "record",
  "own_audio": "record"
}
```

The plan and the folders are left out: they are `voice-plan.json`, `recordings`, `takes`,
`work` and `mod` beside the project file (see the layout above).

`game_dir` and the programs are found by themselves (see the tools); give them only if they
aren't, e.g. `"ffmpeg": "C:/Tools/ffmpeg/bin/ffmpeg.exe"`.

| Setting | Meaning |
|---|---|
| `game_dir` | The game's install folder. Fills in `esm`, `pak` and `game_paks`. Optional for a Steam or Xbox app install: it is found. |
| `npc_plugin` | The plugin that defines the NPC record (and holds their own lines). Always the NPC mod's original: it is only read. |
| `copies_plugin` | Where the copies of stock lines go: `new` (the default), an add-on plugin of their own; or `npc`, a copy of the NPC mod's plugin with them added. See "Where the copies go" below. |
| `npc` | The NPC, one of `npc_plugin`'s: their editor id (`MyFollower`), or their form id in it (the last 6 digits, `000ABC`). `plan` logs who it found: `PLAN_NPC editor_id=... name=... defined_in=... form_id=...`. A full 8-digit id as your add-on sees it (`01000ABC`) still works, and is checked. |
| `masters` | Leave it out: `plan` works out the add-on's masters (`Oblivion.esm`, then the NPC's plugin) and logs `PLAN_MASTERS`. Give it only for an unusual set; `plan` refuses one that lacks the NPC's file. Not used with `copies_plugin` `npc` (the NPC plugin's own are used). |
| `output_plugin` | `copies_plugin` `new`: the file name of the add-on plugin the tool writes. Not needed with `npc`. |
| `prefix` | A short unique word. It names the copy quests (`<prefix>Copies006`), the dialogue assets and the events. |
| `container` | The name of your paks, without `_P`. Must be unique in the player's load order. |
| `dial_types`, `topics` | Which stock lines to copy; see step 2. |
| `quests` | Optional: only copy stock lines from these quests, e.g. `["Generic"]`. |
| `own_lines` | Optional: also voice the NPC plugin's own lines; see step 2. |
| `own_quests` | Optional: only own lines from these quests (editor ids). |
| `no_copies` | Optional: no stock lines, only own lines. No add-on plugin is written then. |
| `npc_syncmap` | With `own_lines`, or with `copies_plugin` `npc`: the NPC mod's own `Data\SyncMap\<plugin>.ini`, if it has one. Its entries are kept; see step 8. Leave it out if the NPC's mod has none. Left out, the tool uses `SyncMap\<plugin>.ini` beside `npc_plugin` if there is one (`TOOLS_DETECTED npc_syncmap=...`); set it when the SyncMap is in another mod (a patch's plugin, the original's SyncMap). |
| `warn_priorities` | Optional: warn when a copy quest lands on one of these quest priorities. Give your NPC's own dialogue quest priority here. |
| `plan` | Optional (default `voice-plan.json` beside the project file): where the plan is written and read. Keep it with your mod's source: it holds the form ids. |
| `work_dir` | Optional (default `work`): a scratch folder for stock recordings, caches and staging. About 1 GB for ~1,000 lines with lip sync. |
| `copies_audio` | Where the copies' audio comes from: `record` (default: your files), `speak` (the target voice says them) or `convert` (CosyVoice turns `copies_source` into the target voice; see step 5). |
| `copies_source` | For copies set to `convert`: `stock` (default: the game's recording), `yours` (your take or recording, else the game's) or `stockvoice` (the stock voice says the words anew). |
| `own_audio` | Where the own lines' audio comes from: `record` (default), `speak` (the target voice says them) or `convert` (CosyVoice turns `own_source` into the target voice; see step 5). |
| `own_source` | For own lines set to `convert`: `stockvoice` (default: recreated in the stock voice from the line's template), `voice` (`source_voice` says them) or `yours` (your take or recording). |
| `target_voice` | `clip` (default): the lines are made in the `convert_to` voice. `stock`: they stay in the NPC's stock voice and nothing is converted (see step 5). |
| `source_voice` | For `own_source` `voice`: one audio file of the voice that says the own lines before they are converted (one speaker, about 4-15 s of plain speech). |
| `recordings` | A line set to convert or speak that has a recording of its own: `ignore` (default: the line is generated; the recording is a sample to pick), `as_is` (its recording, as it is) or `convert` (its recording converted into the target voice). |
| `audio_dir` | Optional (default `recordings`): where your recordings are, one folder or a list of folders. A recording here wins over a generated one. Not needed when every line is generated. |
| `takes_dir` | Optional (default `takes`), for `convert` from `yours`: your takes (`<file_key>.<ext>`, any voice) to turn into the target voice. |
| `convert_to` | For `convert` and `speak`: one audio file of the voice the NPC should have, e.g. `voice\stella-sample.wav` (relative to the project file). One speaker, about 4-15 s of plain speech, no music, echo or noise; WAV or FLAC best. Every generated line takes this voice: its sound, not its words or mood. Only a voice you have the rights to. |
| `build_to` | `project` (default): the build goes into the project's `output` folder. `folder`: into `mod_dir`. A project file that names `mod_dir` without `build_to` builds into `mod_dir`, as before. |
| `mod_dir` | With `build_to` `folder`: your voice mod's own folder, which the build writes, in MO2 layout: the tool creates `Data` and `Paks` in it. A new folder, never the NPC mod's (the build refuses a folder holding `npc_plugin`). It can be a folder in MO2's `mods`, but then close the game before every build. |
| `pak_folder` | Optional subfolder of `Paks\~mods` for the paks, for example your mod's Nexus id. Default: none. |
| `loudness` | `stock` (default): match each line to a stock line's loudness. `none`: keep your levels. |
| `jobs` | Optional: lines built at once by `assets` (default 4). |
| `ffmpeg`, `vgmstream`, `repak`, `retoc`, `uassetgui` | Optional: the programs' paths, when they aren't found. |
| `cosyvoice_root`, `model_dir` | Optional: CosyVoice's folder and model, when they aren't found. |
| `voice`, `voice_folder`, `event_folder` | Leave them out: `plan` reads the stock voice to replace from the plugins and logs it (`PLAN_VOICE ... (from the NPC's race, Breton)`). A stock race gives its own voice; a custom race in `npc_plugin` gives the stock race its record names as its voice race for the NPC's sex (VNAM). Only if `plan` says it can't tell, give all three in the project file (the page doesn't show them). `voice` is the race name in lower case with `_` for spaces, then `_f` or `_m`: `breton_f`, `nord_m`, `dark_elf_f`, `high_elf_m`, `wood_elf_f`, `imperial_m`, `khajiit_f`, `argonian_m`, `orc_f`, `redguard_m`. `voice_folder` is the race name as written, a slash and `F` or `M`: `Breton/F`, `Dark Elf/M`. `event_folder` is `voice` with a slash: `breton/f`, `dark_elf/m`. |

### Where the copies go: `copies_plugin`

The copies of stock lines (step 2) are new dialogue records, so they need a plugin. Two choices:

| | `new` (default) | `npc` |
|---|---|---|
| The plugin | `Data\<output_plugin>`, a small add-on with the NPC's plugin as a master | `Data\<NPC's plugin>`: the NPC mod's plugin, every record of it kept as it was, with the copy quests and lines added |
| In the player's load order | one more plugin to tick, loaded after the NPC's | nothing new: it takes the place of the NPC mod's plugin (your mod below the NPC's mod in MO2) |
| For | any NPC, stock or modded | a modded NPC only (never `Oblivion.esm`) |
| When the NPC's mod updates | nothing to redo for the plugin | build again: your copy of their plugin must follow theirs |
| Sharing it | yours to share | it ships the NPC author's plugin: ask their permission first |

With `npc`:
- `plan` gives the copies free form ids in the NPC's plugin, above its own records, and logs
  `PLAN_TARGET copies_plugin=npc plugin=... its_records=N first_free_from=...`. Switching
  from `new` gives every copy a new id (`PLAN_WARNING the copies move ...`).
- `esp` reads the NPC mod's plugin (`npc_plugin`), adds the copies and writes the result to
  `<mod_dir>\Data` under the same name. It never writes over `npc_plugin` itself. It checks
  that every record of the original came through unchanged and logs
  `ESP_DONE ... copies_plugin=npc ... kept_records=N ... topics_joined=J topics_added=A`.
  A topic the NPC's plugin already edits (often `GREETING`) keeps its quest list, with the copy
  quests added.
- It refuses if the NPC's plugin changed under the plan (new masters, or a record now on one of
  the copies' ids): run `plan` again, then `build`.
- `npc_plugin` must be the NPC mod's original, not a copy this tool made (it refuses one that
  already holds `<prefix>Copies` quests).
- The copies' and own lines' SyncMap entries share `Data\SyncMap\<NPC's plugin>.ini`, so set
  `npc_syncmap` if the NPC's mod ships that file.

## Step 2: Plan the lines

```
python -I tools\npc_voice.py plan --project my-npc.json
```

**Stock lines.** `plan` goes through every stock dialogue line and keeps the ones your NPC
could say. It leaves out lines whose conditions rule the NPC out: another NPC's `GetIsID`,
another race, sex, class or faction. It also leaves out lines with no stock recording for this
voice. Which topics it looks at:
- `dial_types`: whole dialogue types. `Topic`, `Combat`, `Persuasion`, `Detection`, `Service`
  and `Misc` cover everything the NPC says to the player: greetings, persuasion, barter,
  training and repair, combat, crime and detection barks, quest topics.
  (`Topic` is the type of GREETING and the dialogue menu's topics; it has nothing to do with
  the `topics` setting.)
- `topics`: single topics by editor id, in any case, for topics whose whole type isn't listed.
  A topic named here or of a listed type is copied, so naming a topic whose type is listed
  changes nothing: the page greys `topics` out when that is true of every topic named, and
  notes the ones it is true of, or that Oblivion.esm doesn't have. `plan` logs
  `PLAN_TOPICS extra=[...] already_in_dial_types=[HELLO:Conversation, ...] unknown=[...]`.
- The `Conversation` type is mostly NPC-to-NPC chatter. These Conversation topics are said to
  the player, so the example names them: `HELLO` (remarks as you pass), `GOODBYE`, and
  `INFOGENERAL` (the Rumors topic).
- For a first test, a small plan is quicker: add `--dial-types --topics GREETING GOODBYE
  --quests Generic` to the command. Plan again without them once it works: the lines of the
  small plan keep their ids.

**Own lines** (`own_lines`). Every new INFO in the NPC's plugin that the NPC can say and that
has text. A line with no text, or one whose conditions rule the NPC out, is skipped and counted
in `own_skipped`. If an own line has no `GetIsID` condition for your NPC, in the line or in its
quest, `plan` warns: anyone of the same race and sex who says it would get the new voice too.

The output:
- **`voice-plan.json`**: the plan. Every later step reads it.
- **`voice-plan-lines.csv`**: your script. It has one row per recording to make:

| Column | Meaning |
|---|---|
| `file_key` | Name your audio file `<file_key>.<ext>`, e.g. `000876_1.wav` or `OWN_03B673_1.wav`. |
| `kind` | `copy` (a stock line) or `own` (the NPC's own line). |
| `topic` | The dialogue topic (GREETING, Attack, BRIBE, ...). |
| `text` | What the line says. |
| `emotion`, `emotion_value` | The line's emotion and its strength (0-100). |
| `stock_line` | The stock INFO id and response number behind the line, e.g. `0018B2A8_1`: the line a copy copies, or the stock line an own line borrows its lip sync and loudness from. |
| `stock_quest` | A copy: the quest of the stock line. An own line: its own quest. |

The summary line:

```
PLAN_DONE copies=925 responses=950 quests=16 kept_ids=925 new_ids=0 ... own_lines=54 own_responses=54 own_skipped={...} by_topic={...} skipped={...}
```

**Re-planning is safe.** If the plan file already exists, every copy that was in it keeps its
form id, file key and asset names, and every own line keeps the stock line it borrows from. New
copies get new ids, and copies that dropped out have their ids retired, never reused. This
matters because saves remember form ids. Use `--fresh-ids` only before you have released
anything.

## Step 3: Clean the spoken text

```
python -I tools\npc_voice.py spoken --project my-npc.json
```

A line's text is also its subtitle, and some lines carry stage directions: `*LAUGH* You are so
funny`, `[Gasp!] What's going on?`, `<sobbing in pain>`, `(Hic) Eh?`. `spoken` works out the
words each line is said with: the directions taken out, with a laugh (`[laughter]`) where a
laugh, chuckle or giggle stood and a breath (`[breath]`) for a gasp or a sigh. Those are
CosyVoice 3's two documented sounds; other directions (a cough, a yawn, `*BLUSH*`) are left out
of the speech. Words in round brackets are kept unless they start with a direction word:
`(not to be confused with the OC)` is said. The subtitles keep the text as written.

- It writes `<plan>-spoken.json` beside the plan (only the lines whose words aren't their text)
  and fills the script's `spoken` column (`<plan>-lines.csv`): read that column when you record.
- It logs `SPOKEN_LINE key=... directions=[...] spoken=...` per cleaned line,
  `SPOKEN_NOTHING_TO_SAY key=...` for a line that is only directions (`[COUGH]`: record it, or
  give it words), and `SPOKEN_DONE lines=N cleaned=C edited=E text_changed=T nothing_to_say=Z`.
- Change any line's words on the page's Lines tab (**✎ words**; **Reset** goes back to the text
  without its directions; the page logs `UI_SPOKEN key=...`). Your edits are kept when `plan` or
  `spoken` runs again. When the NPC mod later changes a line you edited, `spoken` logs
  `SPOKEN_TEXT_CHANGED key=...` and the Lines tab marks it *text changed*.
- `generate` speaks these words; it cleans the text itself if this step hasn't run. A line set
  to `speak` (or to convert from spoken words) with nothing to say is left out (`GEN_MISSING ...
  reason=nothing_to_say`). Copies converted from their stock recording keep its words, so for
  them the words only guide your recording; copies set to `speak` or to convert from
  `stockvoice` say them.

### Editing the whole script outside the tool

To change many lines' words at once, in a spreadsheet or a text editor, or to send the script
to a voice actor or a proofreader, export it and import it back. On the Lines tab, use the
**Script** row's **Export…** and **Import…** buttons. From the command line:

```
python -I tools\npc_voice.py script --project my-npc.json --export my-script.csv
python -I tools\npc_voice.py script --project my-npc.json --import my-script.csv --dry-run
python -I tools\npc_voice.py script --project my-npc.json --import my-script.csv
```

- The file is a CSV with one row per line. Its columns are `file_key`, `kind`, `topic`, `quest`,
  `emotion`, `text`, `spoken` and `edited`. It is UTF-8 with a BOM, so Excel shows accents
  correctly.
- **Change only the `spoken` column**: the words each line is said with. An empty cell puts the
  line back to its text without directions. `[laughter]` and `[breath]` work as in ✎ words.
- The `text` column is the subtitle. It comes from the plugins, so an import doesn't read it.
  The import logs `SCRIPT_IMPORT_TEXT_IGNORED` for rows that change it.
- The import reads the file however you save it: UTF-8 or Excel's plain "CSV" (Windows-1252),
  and commas, semicolons or tabs.
- It needs the `file_key` and `spoken` columns. You can delete other columns, and leave out rows:
  the lines a file doesn't have stay as they are. Rows whose key isn't a line of the plan are
  skipped (`SCRIPT_IMPORT_UNKNOWN`). A key given twice stops the import, and nothing changes.
- An imported change is the same as a ✎ words edit: it is kept when `plan` or `spoken` runs again.
- The page always runs a dry run first. It shows what would change and asks before it imports.
- It logs `SCRIPT_IMPORT_EDIT key=... was=... now=...` per changed line, and
  `SCRIPT_IMPORT_RESET key=...` per line put back to its text. Then it logs
  `SCRIPT_IMPORT_DONE rows=N edited=E reset=R unchanged=U not_in_file=M unknown=K text_ignored=T
  encoding=... delimiter=... dry_run=yes|no file=...`. Export logs
  `SCRIPT_EXPORT lines=N edited=E file=...`. The page's own log lines start with `UI_`.
- A line already made keeps its audio until it is made again: delete it (×) and generate it.

## Step 4: Fetch the stock references

```
python -I tools\npc_voice.py audio --project my-npc.json
```

This pulls the stock recording behind every line (a copy's stock line, an own line's borrowed
line) out of the game pak and decodes it to `<work_dir>\stock`. It measures each one's loudness
and length into `<work_dir>\refs.json`. `check` uses the lengths, `build` the loudness, and
`generate` the recordings. It ends with `AUDIO_DONE recordings=N lines=N`. Listen to them while
you record yours: the page's Lines tab plays each one (**▶ stock**).

## Step 5: Make the audio

Each line needs one audio file. Copies and own lines are set apart, each with its way. A line
can also be given a sample of your choosing on the Lines page (below), so you can generate
everything and then record, or pick a recording for, the lines you don't like. A recording in
`audio_dir` is used for a line whose way is `record`; for a line made by convert or speak it is
one of the line's samples, used only when picked (a file dropped on the Lines page is picked for
you).

Each kind has three ways, the same for both:

| Way | What happens |
|---|---|
| `record` (default) | You record or supply a file per line. |
| `speak` | The **target voice says the line's words** (CosyVoice's text to speech, with the Clean the spoken text step's words). Nothing is converted. |
| `convert` | CosyVoice turns a **source** into the target voice: the source's words, timing and acting, the target's voice. The source is chosen per kind (below). |

**The source of convert, for Game Dialogue (copies of stock lines), `copies_source`:**

| Source | What is converted |
|---|---|
| `stock` (default) | The game's **stock recording** of the line: the same words, timing and acting, a new voice. |
| `yours` | **Your take** of the line (`takes_dir`), else **your recording** of it (the recordings folder), in any voice; a line with neither is converted from the game's recording. |
| `stockvoice` | The stock voice says the words anew, acted like the line's own recording (for lines whose words you changed: the Clean the spoken text step, or ✎ words). |

**The source of convert, for Modded Dialogue (the NPC plugin's own lines), `own_source`:** these have
no stock recording.

| Source | What is converted |
|---|---|
| `stockvoice` (default) | The line **recreated in the stock voice**: CosyVoice copies the voice and acting of the stock line the new line is built on (its template), has it say the new words, then converts that into the target voice. The middle step is kept as the line's `stockvoice` sample. |
| `voice` | A **source voice** (`source_voice`: a voice clip) says the line, then that is converted into the target voice. Kept as the line's `voice-<clip>` sample. |
| `yours` | **Your take** (`takes_dir`) or recording of the line: you act it in any voice, it comes out in the NPC's. |

The target voice is the same for both kinds: speak has it say the lines, convert turns its
source into it. It is a voice clip (`convert_to`), or, with `target_voice` `stock`, the NPC's
own **stock voice**: then nothing is converted. Modded Dialogue (speak or convert) and Game
Dialogue set to speak are said by the stock voice (recreated from the stock line each is built
on), and that take is the line's audio as it is (its `stockvoice` sample); a sample picked on
the Lines page is used as it is. Game Dialogue would come out as the game already has it, so
`no_copies` is turned on (the Project page ticks and locks it; the command line logs
`PROJECT_NO_COPIES target_voice=stock`): run Plan the lines again to drop the copies. Back on a
clip, `no_copies` stays as it is: untick it to copy the game's lines again. The
sources, `convert_to` and the takes folder are not used then. Make the audio logs
`GEN_TARGET voice=stock` and `GEN_OK ... source=stockvoice converted=no` per line. On the Lines
page the **Target voice** row chooses *a voice clip* or *the NPC's stock voice*. The Lines page sets the ways and sources above its table (**Made by**,
and **Source voice** when own lines convert from a voice).

For a follower with new dialogue, a good start is copies `convert` from `stock` and own lines
`convert` from `stockvoice`: every stock line keeps the game's acting, and every new line is
acted like a stock line with a matching emotion, all in one voice. `speak` is quicker and needs
no stock references, but its acting is the target clip's. Generated lines go to
`<work_dir>\vc` (converted from a recording) and `<work_dir>\tts` (spoken, or converted from
speech), and count without listing those folders anywhere.

A project file from 1.0.0 is read as it was made: there, `speak` was the stock voice saying the
words, then converted. A project naming no source with `speak` is read as `convert` from
`stockvoice`, and an own-line `convert` as `convert` from `yours`; the log says
`PROJECT_AUDIO_MIGRATED`, and the page shows it so and saves it so.

**Recording.** Name each file `<file_key>.<ext>` and put it in `audio_dir`, or use the page's
Lines tab: a line's **samples** panel records from your microphone or takes a file, and files
dropped on the page are matched by name.

**One line at a time: samples.** Made by is the default for each kind. Any line can instead be
made from a sample of your choosing, on the Lines page (**samples**): the stock voice saying it,
the target or audition voice saying it, your recording or an uploaded file. Each sample is
either **converted** into the target voice or **used as is**; each conversion is kept as an
entry of its own, and a radio button picks the entry the line uses. So, to have the stock voice
say a line and convert that: **stock voice**, then **convert → <target voice>**. To act a line
yourself in any voice and have it come out in the NPC's: **● record**, then **convert**. The
choices are kept in `<plan>-choices.json`; Make the audio follows them for every line, and
check and the build read each line's audio from them.

- **Format:** anything ffmpeg reads: `.wav`, `.flac`, `.ogg`, `.opus`, `.mp3`, `.m4a`, `.aac`,
  `.wma`, `.webm`. Any sample rate. Stereo is mixed to mono.
- **Length of a copy:** best close to the stock line. With `lipsync` (step 7) the stock lip
  sync is retimed to your recording, so other pacing is fine; without it, the mouth follows the
  stock timing. `check` lists copies more than 0.25 s or 15 % off. The `audio` step leaves each
  stock recording in `<work_dir>\stock\<stock_line>.wav`, so you can listen to the original.
- **Length of an own line:** free. `lipsync` makes its mouth movement from your recording.
- **Emotion:** the `emotion` column tells you the delivery: Anger, Fear, Happy and so on.
- **Silence:** stock recordings have about 0.10 s of silence before the speech and 0.18 s
  after (the medians of 80 lines each of two voices). **clean up** on a sample cuts or pads its
  edges to this voice's own figures: the median of up to 80 of its stock recordings, measured
  once and kept in `<work_dir>\stock\edges.json` (logged `STOCK_EDGES lead_s= tail_s=`).
  Generated speech gets the same edges (`GEN_EDGES`). Short pauses inside a line are kept.
- **Loudness:** don't worry about it. With `loudness` `stock`, the tool matches every line to
  its stock recording's loudness. Peaks are kept under -0.5 dBFS with a limiter.

**Generating** (`convert` or `speak`) needs CosyVoice (tools, item 6), `convert_to`, and the
stock references (step 4):

```
python -I tools\npc_voice.py generate --project my-npc.json
```

It logs `GEN_OK key=... mode=convert|speak source=...` per line (`source=target` for speak),
`GEN_MISSING` for a line set to convert from yours that has no take (`reason=no_take`), from a
voice with no clip (`reason=no_source_voice`), or whose chosen sample is gone (`reason=no_sample`), `GEN_SAMPLE_CHANGED
lines=N` for lines converted before from another sample (made again), and ends with `GEN_DONE
converted=N spoken=N kept=N skipped=N missing=N failed=N`. More in [Generating the audio with CosyVoice 3](#generating-the-audio-with-cosyvoice-3).

## Step 6: Check your recordings

```
python -I tools\npc_voice.py check --project my-npc.json
```

`check` prints one line per problem, then a summary:

```
CHECK_MISSING key=000876_1 topic=ADMIREHATE text="Don't talk such rot."
CHECK_DUPLICATE key=000877_1 files=['000877_1.wav', '000877_1.mp3']
CHECK_EXTRA file=00876_1.wav (matches no file_key in the plan)
CHECK_LENGTH key=000901_1 stock_s=1.32 yours_s=2.10 text='...'
CHECK_DONE lines=950 supplied=949 missing=1 duplicates=1 extra=1 length_warnings=1 lengths=checked ready=no
```

- Missing and duplicate files stop the build.
- Extra files and length warnings don't, but have a look at them.
- `check` exits with code 0 when every line has exactly one file.

## Step 7: Mouth movement (optional)

```
python -I tools\npc_voice.py lipsync --project my-npc.json
```

This needs a Python with numpy (`pip install numpy`, or the CosyVoice Python). Without it, each
line keeps the stock line's lip sync: right for copies that keep the stock timing, wrong for own
lines. What it does:
- **Copies:** the stock lip sync is retimed to your recording (the two recordings are matched
  word by word). When your timing already matches the stock one, as with converted copies, nothing
  changes: `method=stock`.
- **Own lines**, and stock lines with no lip sync for this voice: the mouth is made from your
  recording by a small model trained on the game's own lip sync for this voice; the brows, eyes
  and the rest of the face come from the borrowed stock line.

The first run extracts this voice's stock facial animations and recordings (a few minutes,
about 500 MB in the work folder) and trains the model (about 10 minutes). Both are cached. It
logs `LIPSYNC_MODEL ... jawOpen=0.83 ...`: how closely the model followed real lip sync on
stock lines it wasn't trained on (1 = exactly), then `LIPSYNC_OK key=... method=...` per line and
`LIPSYNC_DONE`. Run it again after changing recordings: `build` refuses a line's animation made
for other audio (`ANIM_STALE`) and keeps the stock one.

## Step 8: Build

```
python -I tools\npc_voice.py build --project my-npc.json
```

`build` runs `esp`, then `assets`. You can also run them on their own.

1. **`esp`** writes `<mod_dir>\Data\<output_plugin>` and ends with `ESP_DONE ... infos=N`.
   With `copies_plugin` `npc` it writes `<mod_dir>\Data\<NPC's plugin>` instead (see step 1).
   With no copies in the plan it writes nothing (`ESP_SKIPPED`): own lines need no plugin.
2. **`assets`**:
   - It first prepares your audio. Each file becomes a 48 kHz mono WAV in
     `<work_dir>\ready`, at its stock line's loudness. It logs `AUDIO_READY` per line and
     `AUDIO_PREPARED` at the end.
   - The prepared audio is cached. A rebuild only redoes lines whose file changed.
   - Then it builds every line's assets and logs `ASSET_OK kind=copy|own` per line, and
     `ANIM_OK` per new facial animation (from step 7).
   - Finally it packs everything and ends with `ASSETS_DONE`.

It builds 4 lines at a time (`--jobs`). UAssetGUI calls still run one at a time, because
several at once write broken or missing assets. Expect about 3 s per line, about 45 minutes for
1,000 lines. The result in `mod_dir`:

```
<mod_dir>\
  Data\<output_plugin>                                     the add-on plugin (copies)
  Data\SyncMap\<output_plugin stem>.ini                    copy -> dialogue asset map
  Data\SyncMap\<npc plugin stem>.ini                       own line -> dialogue asset map
  Data\Sound\Voice\<output_plugin>\<Race>\<Sex>\*.mp3      timing files for the copies
  Data\Sound\Voice\<npc plugin>\<Race>\<Sex>\*.mp3         timing files for the own lines
  Paks\~mods\[<pak_folder>\]<container>_P.utoc/.ucas/.pak  dialogue, event and face assets (IoStore)
  Paks\~mods\[<pak_folder>\]<container>Voice_P.pak         Wwise banks and Opus audio
```

With `copies_plugin` `npc` there is no add-on plugin: `Data\<NPC's plugin>` holds the copies,
and the copies' SyncMap entries and timing MP3s go with the own lines' (the `<npc plugin>`
rows above).

**The NPC plugin's SyncMap.** Own lines (and with `copies_plugin` `npc`, the copies too) are
mapped in `Data\SyncMap\<npc plugin stem>.ini`, the file the game reads for the NPC's plugin. If the NPC's mod already ships that file, yours
replaces it, so set `npc_syncmap` to theirs: every entry of it is kept, except the lines you
voice. Rebuild if the NPC's mod updates its SyncMap.

## Step 9: Install and test

1. Install the built mod (the project's `output` folder, or `mod_dir` with `build_to` `folder`)
   in MO2: copy the folder into MO2's `mods` folder under your mod's name and refresh, or zip
   its contents and install the zip. With own lines, give it a higher priority than the
   NPC's mod (lower in the left pane), so your SyncMap and timing MP3s win.
2. Tick the plugin, if there is one. Load it after the NPC's plugin; it has the NPC's plugin as
   a master. With `copies_plugin` `npc` there is nothing to tick: your copy of the NPC's plugin
   replaces theirs, so your mod must be below the NPC's mod in MO2's left pane.
   When you update the installed files, copy the new ones over the old. Don't move or delete
   the plugin while MO2 runs: MO2 drops a plugin that disappears from its active list, and adds
   it back unticked.
3. **Close the game before you replace the plugin or paks.** Swapping them while the game runs
   freezes it.
4. In game, talk to your NPC: greet them, open persuasion, barter, ask for rumors, go through
   their own topics, say goodbye, and fight beside them. Every line should be in the new voice,
   at about the same loudness as other NPCs, and quieter with distance.
5. Other NPCs of the same race and sex must keep the stock voice.

If a line is wrong, the build log names it: every line has its `ASSET_OK` (and `ANIM_OK`)
line with its `key`, the `file_key` of the script.

## Releasing it

1. **Zip the built mod**, with `Data` and `Paks` at the top of the zip: the page's Release tab
   writes `release\<output_plugin name>.zip` in the project's folder.
2. **Requirements** for the mod page: UE4SS and UE4SS TesSyncMapInjector (links under
   [What you end up with](#what-you-end-up-with)), and the NPC's mod.
3. **Permissions.** A voice mod for someone else's NPC is a patch of their mod: ask its author.
   Only use a voice you have the rights to: your own, an actor's with their consent, or a
   generated one from a sample you may use.
4. **Keep your sources**: the project file, the plan and the recordings. The plan holds the form
   ids that saves remember, so later versions must be built from it, never with `--fresh-ids`.

## Keeping it up to date

| What changed | What to run |
|---|---|
| Some recordings | `check`, `lipsync`, `build` (for generated lines: `generate --keys ... --force` first) |
| New lines wanted (more topics, own lines) | change the settings, then `plan`, `audio`, record or `generate` the new rows (`check` lists what's missing), `check`, `lipsync`, `build` |
| The NPC's mod was updated | `plan` (kept lines keep their ids), `audio`, record or `generate` the new rows, `check`, `lipsync`, `build`. If its SyncMap changed, `build` picks it up from `npc_syncmap`. With `copies_plugin` `npc` this is a must, even when no lines changed: your plugin is a copy of theirs. |
| The game was updated | make new mappings (see the tools), delete `<work_dir>\game-pak-list.txt`, then `audio`, `lipsync`, `build` |

## Generating the audio with CosyVoice 3

[CosyVoice 3](https://github.com/FunAudioLLM/CosyVoice) and its `Fun-CosyVoice3-0.5B` model
make speech in a voice they hear in a short sample. `generate` uses it two ways:
- **Convert** (voice conversion): a recording in, the same speech in the target voice out. Its
  words, timing and acting stay; only the voice changes. Copies keep the stock line's timing
  exactly (no trimming), so the stock lip sync fits as it is. Everything else is trimmed to
  the silence the stock recordings have before and after the speech (cut, or padded where it
  has less), so it starts and stops as the game's lines do: `GEN_EDGES lead_s= tail_s= from=project|default`.
  A pop at the edges (as clean up finds them) is silenced first: `POP_REMOVED file= at_s=<start>-<end>`.
- **Speak** (text to speech): the target voice says the words (CosyVoice's instruct mode, with
  the target clip as the voice: no transcript of it needed). Nothing is converted. The speech is
  kept as the line's `voice-<target clip>` sample, and used again while it is there (`--force`
  makes it anew): `GEN_OK ... mode=speak source=target voice=<clip> reused=yes|no`.
- **The stock voice, as convert's source** (`stockvoice`): CosyVoice speaks the text using the
  borrowed stock line's recording as its example, so it copies that line's emotion and pace (an
  Anger line comes out angry). That take, in the stock voice, is then converted to the target
  voice. A take whose length doesn't fit its text (a word skipped or repeated) is made again, up
  to 4 times (`STYLED_RETRY`).
- **A source voice, as convert's source** (`voice`): the `source_voice` clip says the text, then
  that is converted to the target voice (`SAMPLE_OK ... name=voice-<clip>`).

Settings: `copies_audio`, `own_audio`, `copies_source`, `own_source`, `source_voice`, `convert_to`
(the target voice: a few seconds of clean speech, ideally in the delivery you want most),
`takes_dir` (for converting your takes). Only use
a voice you have the rights to. `references\` holds some freely licensed voices to start from
(Expresso, VCTK): its README lists them and their licences.

```
python -I tools\npc_voice.py generate --project my-npc.json
python -I tools\npc_voice.py generate --project my-npc.json --keys 000876_1 OWN_03B673_1 --force
```

- It runs with CosyVoice's own Python by itself (`PYTHON_SWITCH ... reason=cosyvoice`).
- Lines already made are kept; `--force` makes them again, `--keys` only some (the page's
  **↻ generate** does both for one line).
- A line with a recording in `audio_dir` is left alone (`skipped`).
- Changing a line's mode removes the other mode's file for it (`GEN_REMOVED`).
- Expect 5-10 s a line on an NVIDIA graphics card. Listen to the result: generated speech
  sometimes slurs or stresses a word oddly. Re-make such a line with `--keys ... --force`, or
  record it.

**Auditions: try a voice on a few lines first.** Before generating every line in a voice,
hear what it makes of a few:

```
python -I tools\npc_voice.py generate --audition --project my-npc.json --keys 0008FF_1 OWN_00A4FE_1 --convert-to voice\ex04.wav
```

It makes those lines in the `--convert-to` clip's voice (empty: the project's `convert_to`) into
`<work_dir>\audition\<clip name>\<file_key>.wav`, whatever their mode: a copy is converted from
its stock recording (or your take), an own line spoken (or your take converted). It logs
`GEN_AUDITION key=... voice=<clip name> file=...` per line. The build never reads that folder,
and your recordings and generated lines are left alone.

**Samples: one line in a voice, to choose from.** The Lines page's samples panel runs:

```
python -I tools\npc_voice.py sample --project my-npc.json --keys OWN_00A4FE_1 --source stockvoice
python -I tools\npc_voice.py sample --project my-npc.json --keys OWN_00A4FE_1 --source voice --voice-clip voice\ex04.wav
```

`--source stockvoice` has the stock voice say the line's words (zero-shot from its stock
recording, or its template's for an own line, with that recording's transcript) into
`<work_dir>\samples\<file_key>\stockvoice.wav`; `--source voice` speaks them straight in the
clip's voice (CosyVoice's instruct mode; `--voice-clip` defaults to `convert_to`) into
`voice-<clip name>.wav`. It logs `SAMPLE_OK key=... name=... seconds=...` per line,
`SAMPLE_FAIL key=... name=... reason=|error=`, and `SAMPLE_DONE made=N failed=N`. A sample isn't
used until it is chosen; choosing it to convert makes `generate` convert it into the target voice
(`vc\<file_key>.wav` for a recording or upload, `tts\<file_key>.wav` for a spoken sample). Every
conversion `generate` makes is also kept as a sample, `conv-<sample>-to-<voice>.wav` (a hard link to
the line's audio: no extra space), so it stays to choose after the line is converted again; GEN_OK
says `kept_as=<name>`. A line converted from the stock voice or a source voice keeps that speech
as a sample there too, so a new target voice only redoes the conversion; a line spoken by the
target voice keeps its speech as its `voice-<target clip>` sample. The older `audition\<clip>\` files show up as samples (*old audition*).

**Changing the target voice.** `generate` records the voice clip each line was made in
(`<work_dir>\generated-voices.json`: the clip's path and a hash of its content, so a renamed clip
is still the same voice). Lines made in another clip are kept, and counted:
`GEN_OTHER_VOICE lines=N voice=<new> remake=no ... made_in=<old>`. `--remake-other-voice` makes
them again in the new voice (`remake=yes`). Lines made before voices were recorded are taken as
made in the old voice when the page's target voice changes (`UI_VOICE_STAMPED lines=N
voice=<old>`). The Make the audio card then reads *Out of date: ... N made in another voice*,
with a **Make them again in <voice>** button.

`vc` (convert every copy's stock recording) and `tts` (speak every own line) are the older
single-purpose commands; `generate` does both and more.

## Quick reference

```
python -I tools\npc_voice.py plan    --project my-npc.json   lines -> voice-plan.json, voice-plan-lines.csv
python -I tools\npc_voice.py script  --project my-npc.json --export s.csv / --import s.csv   the words, out and in
python -I tools\npc_voice.py audio   --project my-npc.json   stock references -> work\stock, work\refs.json
python -I tools\npc_voice.py generate --project my-npc.json  generated audio -> work\vc, work\tts
python -I tools\npc_voice.py check   --project my-npc.json   missing, duplicate, extra files; lengths
python -I tools\npc_voice.py lipsync --project my-npc.json   mouth movement -> work\lipsync (numpy)
python -I tools\npc_voice.py build   --project my-npc.json   esp + assets -> mod_dir
python -I tools\npc_voice.py esp     --project my-npc.json   only the add-on plugin
python -I tools\npc_voice.py assets  --project my-npc.json   only the paks, SyncMaps and MP3s
python -I tools\npc_voice.py generate --project my-npc.json  make the audio with CosyVoice (convert / speak)
python -I tools\npc_voice.py sample --project my-npc.json --keys K --source stockvoice|voice   one line's sample
python -I tools\setup_tools.py                               find and install the programs (--cosyvoice too)
python -I tools\npc_voice_ui.py                              the web page
```

`python -I tools\npc_voice.py <command> --help` lists every option of a command.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| A stock line plays the stock voice | Check the plugin is ticked and loads after the NPC's plugin, and that TesSyncMapInjector is installed. Some lines can't be copied: a quest line written for one named NPC (`GetIsID`) stays stock. |
| An own line plays the old audio, or other lines of the NPC's mod went quiet | Your mod must win over the NPC's mod in MO2 (its SyncMap and MP3s). If lines the tool doesn't voice went silent, `npc_syncmap` wasn't set: their entries were dropped. |
| A line is silent | The timing MP3 must be 44.1 kHz MPEG-1. The tool writes that; don't replace the MP3s by hand. Check the `.ini` files in `Data\SyncMap` and both paks are installed. |
| Far too loud, the same at any distance | A voice bank without the game's voice chain. The tool builds every bank from a stock one and refuses one without the chain. If you see this, report it. |
| Mouth out of step, or still | Run `lipsync` before `build`, and again after changing recordings (`ANIM_STALE` in the build log). |
| `LOUDNESS_CAPPED` in the build log | Reaching the stock loudness would need more than 9 dB of limiting, so the line stays quieter. Usually the recording is very quiet or has one loud click. |
| `npc_voice: error: the NPC's race ... is not a stock race` | The NPC has a custom race: give `voice`, `voice_folder` and `event_folder` (step 1). |
| UAssetGUI fails, or assets come out empty | Check the mappings file is where the Setup tab says (`Data\Mappings\OblivionRemastered.usmap` beside a portable UAssetGUI, else `%LOCALAPPDATA%\UAssetGUI\Mappings\`) and was made from the game version you have. |
| The page says "bad key" | Open the address the window printed (`UI_READY version=... url=...`): the key is in it. |
| `CosyVoice is not installed` | Install it (tools, item 6), or give `cosyvoice_root` and `model_dir`. |
| `GEN_MISSING ... reason=no_take` | The line is set to `convert` from `yours` but has no take in `takes_dir` or recording: add one, or choose another source. |
| `GEN_MISSING ... reason=no_source_voice` | Own lines are set to `convert` from `voice` but `source_voice` names no clip that exists: choose one (Lines page, **Source voice**). |
| `npc_voice: error: lipsync needs numpy` | Install numpy into the Python you run (see the tools); a `--user` install is not seen with `-I`. |
| `npc_voice: error: ...` | The message names the file or setting. A missing setting reads `missing --audio-dir (on the command line or in the project file)`. |

---

# Part 2: How it works

## How a line reaches the speaker

The Remaster runs the original game's dialogue engine, and plays the audio through Unreal and
Wwise. The engine decides which line an NPC says from the plugin records:
- a topic (DIAL) holds lines (INFO);
- each line belongs to a quest and has conditions;
- the first line whose conditions pass is said, quest by quest from the highest priority down.

For one line, the audio chain is:

```
plugin INFO 02000876
  -> Data\SyncMap\<plugin>.ini:  000876=/Game/Forms/miscellaneous/dialog/<asset>.<asset>
       (read by TesSyncMapInjector)
  -> TESTopicInfo asset <asset>                              [IoStore container]
       Responses[n].AkAudioEvents: {Sex, Race, VoiceType} -> event
  -> AkAudioEvent Play_<voice>_..._<n>                       [IoStore container]
  -> Wwise bank Event/English(US)/<event>.bnk                [voice pak]
  -> Opus audio Media/English(US)/<media id>.wem             [voice pak]
plus  Data\Sound\Voice\<plugin>\<Race>\<Sex>\<Quest>_<TOPIC>_00000876_<n>.mp3
```

The `TESTopicInfo`'s map is keyed by **sex + race + a three-value voice setting** (Legacy,
Alternate, Beggar). Oblivion has no per-NPC voice types. So every Breton woman says "Good day."
with the same recording.

## Game Dialogue: copies of stock lines

A stock line can't be revoiced for one NPC without changing it for everyone of that race and
sex. So the tool doesn't change any stock line. It gives the NPC **its own copy** of each stock
line it can say, and voices the copy.

For every stock INFO in the plan, the add-on plugin holds a new INFO in the same topic:
- **The same text, emotions, flags, result script, choices and conditions** as the stock line.
- **Three more conditions in front:**
  - `GetIsID <npc> == 1`: only your NPC can say it.
  - `GetQuestRunning <source quest> == 1`: only while the stock line's quest runs.
  - The source quest's own quest-level conditions. Quest conditions don't carry over when a line
    moves to another quest. `Generic`'s, for example, are "not in the Shivering Isles", "a
    playable race" and "not in faction 0x1CE9E".
- **A copy quest one priority step above the source quest.** `Generic` is priority 5, so its
  copies go to `<prefix>Copies006`. The engine tries quests from the highest priority down, so
  the copy is tried just before the stock line. It still comes after any higher-priority quest
  that would have beaten the stock line. Your NPC's own dialogue quest keeps its standing, and
  `warn_priorities` warns if a copy quest would tie it.
- **No `PNAM` (previous line)**, so copies are ordered as written, like the stock lines.
- **Random groups closed.** Many stock lines (greetings, goodbyes, chatter) are flagged Random:
  the game pools the passing Random lines one after another and picks one, until a line flagged
  Random End. Few stock groups have one, so the NPC's pool would run on from the copies into the
  stock lines, and some lines would come out in the stock voice. Each run of Random copies is
  closed with Random End: by a copy whose conditions are a subset of all the others' (it passes
  whenever any does), moved to the end; or, with none, per group of copies with the same
  conditions (disposition bands, for one), the most specific group first. `esp` logs
  `ESP_RANDOM_END closed=N by_broadest_line=B by_condition_group=G already_closed=A`.
- **Old-format records converted.** 47 stock INFOs still use the 2006 format. Their conditions
  are 20-byte `CTDT` instead of 24-byte `CTDA`, and their script header is an empty `SCHD`. The
  copy gets the same fields as `CTDA` and an empty `SCHR`.

Each touched topic gets a DIAL override listing the stock quests plus the copy quests. The
plugin's form ids start at `<masters>000800` (with `copies_plugin` `npc`: in the NPC plugin's
own index, after its own records).

**Why the NPC can't say the stock line any more:** for this NPC, the copy (one priority step
up) always passes when the stock line would. Other NPCs fail `GetIsID` on the copy and fall
through to the stock line, unchanged.

**What `plan` rules out:** only plain AND conditions on the speaker that can never pass for this
NPC:
- `GetIsID` / `GetIsReference` of someone else;
- `GetIsRace`, `GetIsSex`, `GetIsClass`, `GetInFaction` that don't match the NPC's record.

Anything else (disposition, cells, quest stages, OR groups, conditions on the target) is kept and
checked by the game at runtime, exactly as for the stock line.

## Modded Dialogue: voiced in place

The NPC's own lines are new INFOs that only the NPC's mod uses, so they need no copies and the
plugin isn't touched. Each is given a dialogue asset and mapped to it in the SyncMap the game
reads for the NPC's plugin (`Data\SyncMap\<npc plugin stem>.ini`). The tool writes that file
whole: the entries of the NPC mod's own copy (`npc_syncmap`) and then its own lines. That's why
your mod must win over the NPC's mod.

A dialogue asset is built on a stock one, and a new line has none. So each own line **borrows
a stock line**, chosen once at plan time and kept on re-plan:
1. a stock line with a recording in this voice for every response;
2. with the same response numbers;
3. then the same emotion for each response;
4. then the closest length of text, a stand-in for the spoken length.

The borrowed line gives the dialogue asset, the Wwise bank to clone (and so the voice chain),
the loudness reference, and the upper face of the new lip sync. `speak` also takes its delivery
from it.

**What `plan` skips:** own lines with no text, and own lines whose conditions (or their quest's)
rule the NPC out. The test is the same as for stock lines.

## How each piece is made

**The SyncMap line** maps the line's 6-digit local form id to its dialogue asset, in the
`[Meshes]` section.

**The dialogue asset (`TESTopicInfo`)** is a clone of the stock line's own asset (a copy's
stock line, an own line's borrowed line):
- extracted from the game with `retoc to-legacy` and edited as JSON with UAssetGUI;
- it keeps the stock facial animation (lip sync) and every other race's entries;
- only the entries for the NPC's race and sex are pointed at the line's events, for every voice
  setting. The NPC's voice setting doesn't matter.

**The event (`AkAudioEvent`)** is cloned from a working voice event, `tools\templates\`. Its
event name, Wwise hash (FNV-1 32-bit of the lower-case name), media id, folder and the two
duration fields are rewritten for the line.

**The Wwise bank** is cloned from the stock line's own bank, and that matters:
- A stock voice bank has the line's sound inside the game's voice chain: distance attenuation,
  six actor-mixers leading to the voice bus, and effects.
- The tool gives the sound, the play action, the event and the media new ids derived from the
  event name, and keeps the chain as it is. So the line plays like stock dialogue: in 3D,
  quieter with distance, under the voice volume slider.
- A bank with a bare sound plays straight to the master bus at full level. The tool refuses to
  build one.

**The audio** is an external Wwise Opus file: 48 kHz mono, 20 ms frames, about 72 kbps (stock
lines are about 70), with the seek table and MD5 hash chunk Wwise expects.

**The timing MP3**:
- The original engine reads a loose MP3 for each line, to know the line's length.
- It must be **44.1 kHz MPEG-1** (32 kbps mono, as stock). A 24 kHz MP3 left a line silent in
  testing.
- A copy's is `<CopyQuest>_<TOPIC>_<8-digit local id>_<n>.mp3` in the add-on plugin's voice
  folder. An own line gets the same name with its own quest, plus `<TOPIC>_<id>_<n>.mp3`, in
  the NPC plugin's voice folder.

**Packing:**
- The dialogue and event assets go into an IoStore container with `retoc to-zen` (UE 5.3),
  which is then checked with `retoc verify`.
- The banks and audio go into a separate V11 pak with repak.

## Mouth movement

A line's lip sync is a facial animation (`AnimSequence`) per race, sex and voice setting, named in
the dialogue asset's `Animations` map. It holds curves only, on `SKEL_HumanoidHeadRig`: about 160
face-rig controls such as `CTRL_expressions_jawOpen`, `..._mouthFunnelUL`, `..._eyeBlinkL`, keyed
30 times a second. `face_anim.py` reads and writes them: each curve is cubic, with float key
times, then a value and two tangents per key.

`lipsync` writes `<work_dir>\lipsync\<file_key>.json` (the curves) for each line that needs a new
animation:
- **Retimed (copies):** dynamic time warping matches the frames of your recording to the stock
  recording's (log-mel spectra). Each frame of the new animation takes the stock animation at the
  matched time. A copy whose timing is within a frame of the stock line's keeps the stock
  animation.
- **Generated:** a network (two hidden layers, numpy only) reads 0.4 s of log-mel spectrum around
  each frame and gives the 164 mouth, jaw, lip, tongue and neck curves. It's trained on every
  stock line of this voice that has a recording and an animation (2,000 for Breton women), with
  one line in ten held out to score it. Its outputs are scaled around their mean so they move as
  much as real lip sync (a plain regression moves less). The other curves come from the
  borrowed line's animation stretched to the new length, or, where the borrowed line has none for
  this voice, from the stock animation closest in length.

`assets` builds each new animation on the stock animation it came from: same skeleton and codec,
a new curve list and curves, `SequenceLength` set. The curve names go into the package's name map
within its `NamesReferencedFromExportDataCount`; a name past it fails at load. The dialogue
asset's entries for the NPC's race and sex point at the new animation, and get added where the
stock line had none.

## Loudness

`audio` measures each stock recording's integrated loudness (EBU R128) and peak.

`assets` brings each of your lines to **its own stock line's** loudness, within 0.3 LU:
- A shout stays as loud as the stock shout, and a whisper as quiet as the stock whisper.
- Where the gain would push peaks over -0.5 dBFS, a fast limiter (`alimiter`) shaves the peaks.
  It is never asked for more than 9 dB. Past that, the line stays quieter (`LOUDNESS_CAPPED`).

## Names and ids

For a copy with local form id `0x000876`, quest `<prefix>Copies006` and topic `ADMIREHATE`, and
an own line `0x03B673` in topic `GREETING` of quest `MyQuest`:

| Thing | Copy | Own line |
|---|---|---|
| INFO | `<masters index>000876`, e.g. `02000876` (new) | `0103B673` (unchanged) |
| File key (your audio file) | `000876_<n>` | `OWN_03B673_<n>` |
| Dialogue asset | `<prefix>_admirehate_00000876` | `<prefix>_own_greeting_0003b673` |
| Event | `Play_<voice>_<prefix>copies006_admirehate_00000876_<n>` | `Play_<voice>_<prefix>own_greeting_0003b673_<n>` |
| Bank | `<event>.bnk` | `<event>.bnk` |
| Media id | FNV-1 32-bit of `<event>/media` | the same |
| Timing MP3 | `<prefix>Copies006_ADMIREHATE_00000876_<n>.mp3` | `MyQuest_GREETING_0003B673_<n>.mp3` and `GREETING_0003B673_<n>.mp3` |

Asset and event names use the prefix in lower case. All names come from the plan, which is why
a re-plan keeps them.

## Files in the work folder

| Path | What |
|---|---|
| `game-pak-list.txt` | The game pak's file list, made once. |
| `extract\` | Stock banks and WEMs pulled from the game pak. |
| `stock\<stock_line>.wav` | The decoded stock recordings. |
| `refs.json` | Each stock recording's loudness, peak and length, and which one each line uses. |
| `vc\`, `tts\` | Generated audio: converted lines (`vc`: from the game's recording, a take, a recording or an upload), spoken lines (`tts`: from a spoken sample; older stock-voice takes in `tts\styled`). |
| `samples\<file_key>\` | A line's samples: `stockvoice.wav`, `voice-<clip>.wav`, `rec-<time>.<ext>`, `upload-<time>.<ext>`, cleaned-up copies `clean-<sample>.wav`, and its conversions `conv-<sample>-to-<voice>.wav`. |
| `stock\edges.json` | The silence this voice's stock recordings have before and after speech (clean up and generating trim to it). |
| `preview\<file_key>\` | Copies played at the build's loudness (the Lines page checkbox), kept while their sample is unchanged. |
| `takes\` | Your takes, as WAV, for converting. |
| `logs\` | The last run of each command from the page (`<command>.log`). |
| `ready\` | Your audio, prepared for the build, with `cache.json`. |
| `stock_legacy\` | Stock dialogue assets extracted from the game. |
| `face\` | This voice's stock facial animations, and their lengths. |
| `lipsync\` | The mouth model (`model_<voice>.npz`) and each line's new curves. |
| `assets\` | The JSON of every edited asset. Useful when something looks wrong. |
| `staging_zen\`, `staging_voice\` | What went into the two paks. |

## Limits

- **The copies are frozen at build time.** Lines that other mods add to stock topics, or change,
  aren't covered. A mod that edits a stock line's conditions doesn't affect the copy.
- **Say-once lines** count separately for the copy and the stock line. The NPC only ever reaches
  the copy, so in practice the line is still said once.
- **Generated lip sync is learned, not hand-made.** On stock lines it hasn't seen, it follows
  the real jaw and lips closely (correlation about 0.8), but expect it a little less crisp than
  the game's own.
- **One NPC per project.** For several NPCs, make one project (and one plugin and container
  name) each. Two NPCs from the same plugin with own lines would both write that plugin's
  SyncMap: give them one project's worth of own lines at a time, or merge the files by hand.
- The voice setting (Legacy/Alternate/Beggar) isn't used: the line's asset maps all three to the
  new voice.

## The other tools in this folder

- `custom_dialogue.py` reads and writes plugins for `npc_voice.py`. Its own commands (`scan`,
  `voice-script`, `syncmap`) are an older manual workflow, where you made every asset yourself;
  `npc_voice.py` replaces it.
- `cosyvoice_batch.py` and `stock_voice_refs.py` hold the CosyVoice and stock-audio steps that
  `generate`, `vc`, `tts` and `audio` use.
- `wwise_opus.py` writes the Opus WEM files.
- `face_anim.py` reads and writes facial animations; `lipsync.py` (numpy) makes their curves.
- `tool_paths.py` finds the programs, the game, numpy and CosyVoice, and keeps caches in the
  tool's `cache\` folder (`use_local_caches`); `setup_tools.py` installs what's missing, where
  and how you say.
- `npc_voice_ui.py` serves the web page (`ui\index.html`). It runs the commands above as
  separate processes, and reads the plan, the logs and the audio folders for the Lines tab.
- `package_release.py` packages the tool itself for release: the Nexus zip, the Nexus description
  (the README in BBCode) and a GitHub copy in a repo of its own. Its `--help` says where each goes.

## Tests

```
python -I -m unittest discover -s tests
```

Any Python 3.10+ runs them. The lip sync tests need numpy (setup installs it) and are skipped
without it. They don't need the game, the programs, the network or CosyVoice.
