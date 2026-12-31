# Custom Dialogue

**Give any NPC in Oblivion Remastered a voice of their own.** Record the lines yourself, have a voice
actor record them, or generate them with CosyVoice 3. Custom Dialogue turns the audio into a mod
that is ready to install: the plugin, the Unreal and Wwise assets, the loudness, the mouth movement
and the SyncMap files.

It is a tool for mod authors, and it runs on your PC from a page in your browser. Players of the mods
you make need neither the tool nor Python.

**Download it from GitHub:** https://github.com/DerHeimataerde/Oblivion-Remastered---Custom-Dialogue/releases/latest (the zip under *Assets*). The source code and
the full guide are at https://github.com/DerHeimataerde/Oblivion-Remastered---Custom-Dialogue

## What it voices

- **Game Dialogue**: the stock lines the NPC speaks: greetings, goodbyes, persuasion, barter and other services,
  rumors, and combat and crime barks. The tool copies them for your NPC alone, so every other NPC of
  the same race and sex keeps the stock voice.
- **Modded Dialogue**: the NPC's own lines, the new dialogue in the mod that adds them, such as a follower's talk.
  Those lines are voiced in place, and the NPC's mod is not changed.

Your NPC can be from a mod, or a stock NPC from `Oblivion.esm`.

## What it does for you

- **Plans the lines.** It reads the game's dialogue and the NPC's plugin. It lists every line the
  NPC can say, with its text, the words actually spoken (stage directions taken out) and the stock
  recording it replaces.
- **Fetches the stock recordings** straight from the game's files. They serve as references for
  loudness, length and acting.
- **Makes the audio** in the way you choose for each kind of line:
  - **Record**: your own recordings, from any program. You can also record lines and drop files
    into the page.
  - **Speak**: the target voice says each line's words (CosyVoice 3's text to speech), for
    Game Dialogue and Modded Dialogue alike.
  - **Convert**: CosyVoice 3 turns a source into the target voice, keeping its words, timing and
    acting. For Game Dialogue the source is the game's own line, or your takes and recordings. For
    Modded Dialogue it is the line recreated in the stock voice (in the emotion and pace of
    the stock line it is built on), a source voice of your choosing, or your takes and recordings.
- **Lets you compare and pick.** Each line has a samples panel: the game's line, your recordings,
  takes, uploads, and conversions into different voices. Play them, keep the ones you like, and pick
  the one the line uses.
- **Cleans up recordings.** One click lowers rumble and background noise, removes clicks and
  microphone pops, and trims the silence before and after the speech to what the stock lines have.
- **Matches loudness** to the stock line each line replaces, so the NPC sounds like the people
  around them.
- **Makes the mouth movement** with a lip sync model trained on the game's own lines.
- **Builds the mod** in the layout MO2 expects:
  - an add-on plugin for the stock lines, or a copy of the NPC's plugin with the lines added;
  - the voice pak and the IoStore container;
  - the SyncMap ini files;
  - the timing MP3s.
- **Installs and releases it.** One click installs it in MO2's `mods` folder, and another makes the
  release zip.
- **Logs everything.** Every step logs what it did, line by line, so a fault can be traced to the
  line that has it.

## What you need

To make a voice mod with it:

- Windows and Oblivion Remastered (Steam or the Xbox app).
- **Python 3.10 or later**, from [python.org](https://www.python.org/downloads/). Tick "Add python.exe
  to PATH" when you install it.
- [UE4SS for Oblivion Remastered](https://www.nexusmods.com/oblivionremastered/mods/32), once. It
  dumps the game's type layout (the mappings file) that the asset editor needs.
- The **.NET 8 Desktop Runtime** (x64), from
  [dotnet.microsoft.com](https://dotnet.microsoft.com/download/dotnet/8.0), for UAssetGUI.
- **Optional: CosyVoice 3**, to generate voices. The page installs it for you: about 12 GB with its
  model. It takes about 5 to 10 seconds a line on an NVIDIA graphics card; without one it runs on the
  processor, slowly.

The page's **Setup** tab downloads everything else from each program's own releases: ffmpeg,
repak, retoc, UAssetGUI, vgmstream and numpy. It installs only where you say:
- **Portable**: everything in one folder of your choice, and nothing anywhere else.
- **Installed**: the programs added to your PATH.

To play a mod made with it, players need:

- [UE4SS for Oblivion Remastered](https://www.nexusmods.com/oblivionremastered/mods/32)
- [UE4SS TesSyncMapInjector](https://www.nexusmods.com/oblivionremastered/mods/1272)
- the NPC's mod

## Installing

1. Download the zip of the [latest release](https://github.com/DerHeimataerde/Oblivion-Remastered---Custom-Dialogue/releases/latest) and unzip it anywhere, for
   example `D:\Modding\Custom Dialogue`. Do not unzip it into the game's folder or into MO2's `mods`
   folder.
2. Double-click `Start Custom Dialogue.bat`. It opens the tool's page in your browser. Keep its
   window open while you use the page; close it to stop the tool.
3. On the **Setup** tab, choose **Portable** or **Installed** and a folder. Then press **Install
   missing tools**.
4. **Make the mappings file**, once (and again after each game update):
   1. With UE4SS installed, start the game and load a save.
   2. Press **Ctrl+Numpad 6**.
   3. Back on the Setup tab, press **Install missing tools** again. It copies the file where
      UAssetGUI looks.

The tool is portable. What it downloads, and its caches, stay in its own folder.

## Quick start

1. **New project**: on the Project tab, press **New…**. Give the NPC's name and a folder of its own
   for the project, not the NPC mod's folder.
2. **Pick the NPC**: choose the NPC's plugin (any copy, such as the one in MO2's `mods` folder), then
   the NPC from the list. The tool reads the voice they replace from their race and sex.
3. **Choose the lines**: stock topics, the NPC's own lines, or both. Then choose how each kind gets
   its audio: record, convert or speak.
4. **Steps**: run **Plan the lines**. Then run **Run every step after the plan**, or one step at a
   time. The first mouth movement run trains its model, which takes about 10 minutes.
5. **Lines**: listen to each line. Record or drop files, make samples, clean up, convert, and pick.
   Filters show what is missing, what is too long or too short, and what was made in another voice.
6. **Build the mod** (the last step), then on the **Release** tab press **Install in MO2's mods**. In MO2, press F5 and tick
   the mod, below the NPC's mod.
7. **Talk to your NPC** in game: greet them, persuade them, barter, ask for rumors, go through their
   own topics, and fight beside them.

For a first try, plan a handful of lines and take them all the way to the game before you voice
hundreds.

Every step can also be run from the command line, for example
`python -I tools\npc_voice.py build --project my-npc.json`. The [full guide](docs/GUIDE.md) has
every step, setting, command and log line, and a troubleshooting table.

## Voices and permissions

- **Only use a voice you have the rights to**: your own, a voice actor's with their consent, or a
  sample you are allowed to use.
- **Voicing someone else's NPC makes your mod a patch of their mod.** Ask its author before you
  release it.
- **The included reference voices** in `references\` can be target voices, each with its own
  licence:
  - Expresso (Meta AI): CC BY-NC 4.0. A mod made with one of these voices may not be sold or put
    behind a paywall.
  - VCTK (University of Edinburgh): CC BY 4.0.

  Both licences ask you to credit the dataset on your mod's page.
- **Keep your project file, plan and recordings.** The plan holds the form ids that saves remember,
  so later versions of your mod must be built from the same plan.

## Limits

- **One NPC per project.** Make one project each for several NPCs.
- **The copied stock lines are fixed when you build.** Changes that other mods make to those stock
  lines later don't reach the copies.
- **The mouth movement is learned, not hand-made.** It follows the speech closely, but it is a
  little less crisp than the game's own.

## Credits

Custom Dialogue runs these programs. Setup downloads them; none of them is included in the download.

- ffmpeg, by the FFmpeg developers: https://ffmpeg.org/
- repak, by trumank: https://github.com/trumank/repak
- retoc, by trumank: https://github.com/trumank/retoc
- UAssetGUI, by atenfyr: https://github.com/atenfyr/UAssetGUI
- vgmstream, by the vgmstream developers: https://vgmstream.org/
- CosyVoice 3, by FunAudioLLM (Tongyi Lab): https://github.com/FunAudioLLM/CosyVoice
- UE4SS, by the UE4SS team: https://www.nexusmods.com/oblivionremastered/mods/32
- TesSyncMapInjector: https://www.nexusmods.com/oblivionremastered/mods/1272

Reference voices:
- Expresso, by Meta AI: https://speechbot.github.io/expresso/
- VCTK, by the Centre for Speech Technology Research, University of Edinburgh:
  https://datashare.ed.ac.uk/handle/10283/3443

## Licence

Custom Dialogue is released under the [MIT licence](LICENSE). The reference voices keep their own
licences (above).
