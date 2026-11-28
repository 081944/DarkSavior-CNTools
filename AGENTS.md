# Project Agent Rules

## Mandatory Ymir preflight

Before every Ymir invocation, read `docs/ymir-invocation.md` in full and
follow its preflight, CUE, profile, process, and debug-RPC checks. That
document is the required operational procedure; the address notes in
`docs/ymir-debug-workflow.md` are consulted only after the invocation has
passed those checks. If an older launcher or debug log conflicts with the
procedure, stop and use the procedure's resolved paths and arguments.

## Ymir simulator launch is path-sensitive

Every Ymir invocation must follow this checklist. Do not start the emulator by
guessing a relative path or by passing a path copied from an old profile.

## Automatic rebuild and test

The user authorizes packaging tests for every code or build-rule modification.
After each modification:

1. Rebuild the translated resource tree and BIN/CUE image before reporting the
   change as complete. Record the exact output paths and validation results.
2. Inspect any running `ymir-sdl3` process, close the old test instance, and
   launch the newly generated image. Do not leave an older image running when
   testing a new modification.
3. Use the new instance's resolved CUE/profile and debug pipe for verification;
   do not reuse stale RPC connections or breakpoint state.

1. Use the repository containing this file as the project root. In the current
   workspace it resolves to `E:\HH\DarkSavior-CNTool`. Resolve every path to
   an absolute path with `Resolve-Path -LiteralPath`; the debug helper under
   `tools\debug` derives this root from its own location.
2. Resolve and verify the Ymir executable, the selected `.cue`, and the
   selected profile before starting the process. If any path is missing, stop
   with an error instead of launching Ymir.
3. Parse the selected CUE relative to the CUE file's own directory. Every
   `FILE "..." BINARY` target must exist there, and the data/audio track sizes
   must be checked before launch. Never pass a data BIN where the full CUE is
   required.
4. Use one complete quoted argument string with `Start-Process`, and set
   `-WorkingDirectory` to the directory containing the selected CUE. Do not
   rely on the current shell directory and do not let a path containing spaces
   split into multiple arguments.
5. Reuse the existing profile for the test target by default. A changed CUE
   requires a new Ymir process, but does not by itself require a new profile:
   stop the old instance cleanly, then launch the new CUE with the same
   profile. Creating or selecting a new profile requires explicit user
   approval first. If debugging fails with the reused profile, investigate
   and repair the launch/state/RPC workflow; do not silently create another
   profile as a workaround. A new profile is allowed only when the user has
   approved it, or when the user has explicitly requested an isolated BIOS,
   save-state, or concurrent test. For a DRAM test, inspect that profile's
   `Ymir.toml` before launch and require:

   ```toml
   [Cartridge]
   AutoLoadGameCarts = false
   Type = 'DRAM'

   [Cartridge.DRAM]
   Capacity = '32Mbit'
   ```

   Do not assume the default profile is a DRAM profile; the normal profile may
   have `Type = 'None'`.
6. Never terminate an existing `ymir-sdl3` process just because it reached the
   title screen. Inspect its command line and profile first. If its CUE does
   not match the requested test, stop that old instance cleanly and reuse the
   same profile for the replacement unless the user has approved a separate
   profile for concurrent or isolated testing. Never connect to a pipe by
   guessing a PID, and clean up the client connection after every RPC session.
7. When `--debug-rpc` is used, read `instance.ready` first, then query
   `instance.status`. Do not continue debugging until the selected disc and
   profile have been confirmed. If Ymir shows `No disc inserted`, stop and
   report the exact resolved executable, CUE, profile, working directory, and
   full argument line; do not retry with another guessed path.
8. Record the exact launch command and validation results in the debug log.
   The original game test must use the original CUE under `input\original`;
   a DRAM test may use only the generated test CUE under `output`, while its
   source resources remain the original game files.
9. Start SDL Ymir with `-WindowStyle Hidden` by default. This keeps the
   process and debug RPC available without activating Ymir as the foreground
   window; SDL may still create a visible, non-minimized window. Record the
   Ymir `MainWindowHandle` and the foreground-window owner PID after launch,
   and require that the foreground PID is not the new Ymir PID. If a test
   requires no visible window at all, use `-WindowStyle Minimized` only after
   recording that stricter requirement and validating the resulting state.

Recommended PowerShell shape:

```powershell
$repoRoot = (Resolve-Path -LiteralPath 'E:\HH\DarkSavior-CNTool\').Path
$ymirRoot = (Resolve-Path -LiteralPath (Join-Path (Split-Path -Parent $repoRoot) 'Ymir-src-VDP')).Path
$ymirExe = (Resolve-Path -LiteralPath (Join-Path $ymirRoot 'out\build\Full-x86-64-AVX2-MSVC-Release\apps\ymir-sdl3\ymir-sdl3.exe')).Path
$cue = (Resolve-Path -LiteralPath (Join-Path $repoRoot 'input\original\Dark Savior (Japan).cue')).Path
$profile = (Resolve-Path -LiteralPath (Join-Path $repoRoot 'tools\debug\profiles\ymir-original')).Path
$argumentLine = '--profile "{0}" --disc "{1}" --paused --debug-rpc' -f $profile, $cue
Start-Process -FilePath $ymirExe -ArgumentList $argumentLine -WorkingDirectory (Split-Path -Parent $cue) -WindowStyle Hidden -PassThru
```

The exact paths must be printed and validated before this command is run.

## Workspace artifact layout

- `tools\debug\profiles\`: persistent Ymir test settings, BIOS, backup memory,
  save states, and window state. Preserve these when cleaning `temp`.
- `temp\`: disposable debugger logs, memory captures, screenshots, exploratory
  exports, document scratch files, test intermediates, and generated translation
  trees under `temp\extracted\`.
- `work\`: reproducible translation/build inputs only, including extracted
  original resources, translation text, glyph maps, and staging files required
  by packaging. `work\extracted\` contains only `original`.
- `output\`: generated BIN/CUE/ISO test and release images.
