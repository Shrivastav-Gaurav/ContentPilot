# ContentPilot on your phone and tablet

ContentPilot runs on the VM. Your phone only needs **Tailscale** (signed in, connected) and **Chrome**. The laptop can be off.

Address: `https://postpilot-vm.tail7aeda9.ts.net/`

## 1. Install it (Android Chrome, once per device)

1. Open Tailscale and check it says **Connected**.
2. In Chrome open `https://postpilot-vm.tail7aeda9.ts.net/share`.
3. Chrome menu **⋮ → Install app** (or **Add to Home screen** if you do not see Install app). Confirm.
4. A ContentPilot icon appears on the home screen. Open it once from there.
5. Open LinkedIn, find a post, tap **Share** (or the three dots, then **Send via**). **ContentPilot** is in the share list.

## 2. Test a share

1. On any LinkedIn post: Share → **ContentPilot**.
2. You see the post title, **Added to Inbox**, and three big buttons:
   - **Add to Knowledge now**: ContentPilot suggests topics (ticked chips). Tap chips to change them, then **Add to Knowledge**.
   - **Open in ContentPilot**: opens that post in the Inbox.
   - **Share another**.
3. Share the same post again. It says **Already saved**. Nothing is duplicated.
4. If LinkedIn hides the post behind a login, the screen says ContentPilot could not read it. The link is kept. Tap **Paste the text**, paste the post text, then **Save and sort**.

## 3. Everyday use

- **Clear the backlog:** Inbox → turn on **Triage mode** (or open `/Inbox?mode=triage`). One post at a time: Add to Knowledge, Dismiss, Mark read, or Later.
- **Read what you know:** Knowledge → **Read** tab. Pick a topic. For a TPM and Interview angle are open; tap a block to open the rest. Tap `[P12]` to open the original post. The search box filters across all topics.
- **Jobs:** the top of the Jobs page is a ranked list. Tap a row for details and the Apply link.
- **Backup copy to the phone:** Home or Knowledge → Settings → **Download backup**.

## 4. If ContentPilot is missing from the Share menu

1. Remove the installed app (long-press the icon → Uninstall), then repeat step 1. The share entry is registered when the app is installed from the `/share` address.
2. Chrome → **⋮ → Settings → Site settings → All sites → postpilot-vm.tail7aeda9.ts.net → Clear & reset**, then reinstall.
3. Check `https://postpilot-vm.tail7aeda9.ts.net/api/health` loads and shows `"share_target": true`. If it does not load, Tailscale is not connected.
4. Restart Chrome (swipe it away from recent apps) and look again. Android sometimes needs a minute after installing.
5. Still missing: use the manual way. Open the installed app, paste the link on the first screen, tap **Add**. This does the same thing.
