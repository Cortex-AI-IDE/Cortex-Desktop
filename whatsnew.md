Cortex 3.0.84

- Approvals are easier to answer: the permission card is now Deny, Always allow (Ctrl Shift Enter) and a ▾ menu with Allow once. It lists what "Always allow" covers before you press it. Approving makes the card disappear; denying leaves one short grey line instead of a banner across the chat.

- Denying ends the run properly: the run used to stop without reporting that it had finished, so the chat sat on "Exploring…" with Stop still lit. It now ends cleanly, and your next message is read as the instruction for what to do instead. The separate reject-with-a-reason box and the STOP notice are gone.

- Code stays whole while streaming: a tool card or a thinking block that arrives inside an open code fence no longer cuts the code in two. The fence closes before the card and reopens with the same language after it, so the rest still renders as one code card, brace-heavy code is not mistaken for JSON, and the end of the turn no longer repeats the tail of the block.

- Raw tool markup never reaches your chat: when a model writes its own `<tool_call>` markup into the reply as plain text, it is held back from the chat and from the saved history. A complete call is still run; a cut-off one is never run, so a half-written file is not saved.

- Attachments are one scrollable strip: files, images and pasted text share the same card and scroll sideways instead of stacking up the input box. A paste of more than 10 lines becomes a `.txt` card, and the sent message shows the same card rather than the raw path the AI receives.

- Smoother reading while Cortex writes: the chat follows new text without the pulsing jitter, text appears block by block instead of character by character, and a "↓ New messages" pill appears when you scroll up to read the reasoning. Large diffs no longer freeze the window for over a second when an agent edit lands.

- A welcome screen with Start, Recent and Shortcuts when no file is open: Open Folder, Open File, Ask Cortex to build something, New Chat, New Terminal and Settings, each with its real shortcut, then the last projects that still exist and the main key bindings. It is drawn in the app's own style in both themes.

- Switching projects no longer freezes the window, and no longer leaves the previous project's files in the sidebar. Folder scanning, the skills reload and the recent-projects check now run off the GUI thread; the chat loads the newest messages first. Switching while the AI is working asks first instead of resetting under a live turn.

- Ctrl+Shift+A opens the chat if it is hidden and puts the cursor in the input.

- Fewer false permission popups: a read-only search that merely mentions a risky word no longer raises "Permission Required". The reasoning-loop detector also catches short loops that repeat a few lines three times, so Cortex stops and asks instead of circling for minutes.

Cortex 3.0.87

- Existing provider API keys are migrated to the shared settings on first launch, so Cortex CLI can use keys that were saved before 3.0.86. Previously only keys saved after 3.0.86 were mirrored, which left the CLI showing "needs key" for MiMo, Qwen and other providers.
- Values shorter than 8 characters are ignored during that migration, so a stale one-character vault entry cannot be shared as a key.

Cortex 3.0.86

- Existing provider API keys are copied to the shared settings on first launch, so Cortex CLI can use keys that were saved before this release.

- One setup now works in both Cortex Desktop and Cortex CLI. Telegram/Slack pairing, approved users, notification switches, voice language, MCP servers, switched-on skills, your provider and default model all live under `~/.cortex/` and are read by both apps. A change made in one is visible in the other.

- Provider API keys are shared. Save an OpenAI, Anthropic, Google, OpenRouter, DeepSeek, MiMo or Qwen (Alibaba) key in either app and it works in the other, through the OS keyring with a private 0600 file as fallback.

- Only one app runs the Telegram or Slack bot. The first one to start owns it, the other shows who holds it and offers Take over, and the previous owner stands down within 15 seconds.

- MCP servers added or disabled in either app are seen by the other. Project files (`<project>/.cortex/mcp.json`, `.mcp.json`, `.cursor/mcp.json`) are read by both.

- Slack voice clips are transcribed through the Cortex server, the same path Telegram voice notes use. Slack records them as MP4 with a video mimetype, so Cortex recognises the waveform/display type/file name and sends the audio correctly.

Cortex 3.0.85

- Slack is a second remote channel beside Telegram: pair a DM, send prompts from Slack, get run reports back, and deliver files. It uses Socket Mode, so no public URL or inbound port is needed.

- Overlay scroll bars, per-tool-class "Always allow" grants, a fix for a lone virtual adapter, and a smaller dependency set.

Earlier releases

Cortex 3.0.82

- Finished to-dos are no longer tagged BLOCKED after you press Resume, a task only you can move (an approval, a push) no longer counts as stalled, and an answer you give after the run has ended is delivered instead of cancelling it.

- Source Control shows names correctly: accented and other non-ASCII file names are no longer garbled, a new folder lists its files instead of one blank row, and a change that only touches line endings is marked with an EOL badge instead of shown as an edit.

- A lint and comment baseline with a CI guard, so new warnings cannot quietly pile up.

Cortex 3.0.81

- The image viewer opens at the picture's own size, capped to the screen, with the close button in a bar above the picture instead of floating at the corner. Esc still closes it.

- A code card finishes as soon as its closing fence appears, instead of staying half-drawn until the whole task ends.

- No more flash of a stray window while a Mermaid diagram generates.

Cortex 3.0.80

- Attached files show as cards in the sent message too, not as the path and read instruction the AI receives. A reopened chat shows the same cards.

Cortex 3.0.79

- Attach files to chat by dropping or pasting them: a card above the input shows the name, type and size, and a paste over 100k characters is saved to disk and attached instead of flooding the prompt.

- Cortex stops repeating an answer it has already given, and survives a GPU driver reset instead of closing.

Cortex 3.0.78

- Two computers per account: signing in on a new machine keeps the other one signed in. If the server signs this device out, Cortex says so and offers Sign in again instead of leaving you on a dead session.

- Sign-in can be skipped for local work, and local search no longer asks you to subscribe.

Cortex 3.0.77

- A reply that announces a step and stops, such as "checking the timezone config in Settings:", no longer ends the run as if the task were finished.

Cortex 3.0.76

- Browser for AI uses your own Chrome, with your profile and sign-ins, instead of a separate automated browser. Settings shows whether remote debugging is on.

- Sign-in, 2-step and security-check pages inside the AI browser come back to you as a card.

- SSH and git sign-ins work in the AI terminal: clicking back to the chat no longer leaves the terminal "busy", a refused password asks again with the attempt number, and GitHub tokens are handled.

Cortex 3.0.75

- One password card per SSH login, and the run continues by itself once you have signed in.

- Chat history survives a project folder moving to a new path.

- A startup check no longer loads another project's chat into the one you just opened.

Cortex 3.0.73

- Telegram on your phone: set it up once in Settings > Telegram with your own bot token, then pair your phone with a short-lived code (60 minutes up to unlimited). Cortex can report each run when it starts, is blocked, finishes or fails, with quiet hours so it stays silent at night. Pairing can be revoked at any time from Settings. Included with a Cortex subscription.

- Prompts from your phone: send text, a photo or a voice note. A photo is used as the prompt, a voice note is transcribed first, and the run happens in whichever project is open on your PC. This is off by default, and permission approvals always happen in Cortex on the PC, never from the phone.

- Screenshot on demand: send /screenshot, or simply ask for a picture, and Cortex sends what it looks like right now, even in the middle of a run.

- Images in chat: pictures the agent shows now arrive as a thumbnail that opens full size with zoom and pan, and they stay with a saved chat after you reopen it.

- Live progress card: one Telegram message that keeps updating instead of a burst of new ones. It names the tool that is running and the files it touched.

- Update available pill: Cortex now tells you when the Store has a newer version and takes you straight there.
