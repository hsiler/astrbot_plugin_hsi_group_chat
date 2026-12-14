<div align="center">

<img src="logo.png" alt="Hsi Group Chat" width="96" />

# Hsi Group Chat (`astrbot_plugin_hsi_group_chat`)

[简体中文](README.md) | **English**

[![AstrBot](https://img.shields.io/badge/AstrBot-%3E%3D4.24.0-0b6b60)](https://github.com/AstrBotDevs/AstrBot)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Make your AstrBot feel like a real, context-aware human participant in both group chats and DMs.<br/>
Includes a standalone Web Console for group-chat room-reading & dynamic probability pacing, rule-based message segmentation, proactive group chat with trending/web-search feeds, private-chat companionship, generic OpenAI-compatible TTS voice mode, and member alias management.

</div>

---

## Key Highlights

- **Room-Reading & Dynamic Probability Pacing**: Deterministic pre-filters (commands, stickers/emojis, blocklists, directed human-to-human dialogue) followed by an explainable probability engine (base rate, post-reply hold & linear decay, message quality, substantive content boost, idle warm-up, interest keywords, density cap, fatigue, frequency self-regulation, and human-like silence), topped with a lightweight decision LLM and Smart burst merging.
- **Zero-Token Rule-Based Segmentation**: Splits long replies naturally by line breaks and punctuation with configurable typing delays—no extra LLM calls. Protects fenced code blocks, URLs, paired brackets/quotes, and `&&tag&&` meme markers, skips structured lists/help menus, and detects conflicts with AstrBot's native or third-party segmenters.
- **Proactive Group Chat & Dual-Track Live Feeds**: Disabled by default and built to stay unobtrusive (minute-precision active hours, idle thresholds, cooldown intervals, daily caps, unanswered-message stop, and a model `SKIP` escape hatch). Supports zero-key hot feeds (Bilibili, Tieba, Zhihu) + custom RSS/Atom, as well as optional `web_search`-enabled models.
- **Private-Chat Companionship**: Fully decoupled from group chats. Features semantic debounce for burst messages, in-flight serialization, quote resolution, lightweight sticker reactions/filtering, time-gap awareness, soft late-night cues, one-way public group-context awareness, and proactive DM scheduling (Direct single-anchor mode or Thought + Expression two-stage mode with randomized interval scheduling and unanswered backoff).
- **Generic OpenAI-Compatible TTS Voice Mode**: Works with any OpenAI-compatible `POST /audio/speech` endpoint (cloud or self-hosted). Supports always-on, randomized voice windows with cooldowns, per-reply probability, reply-to-voice boost, and model-initiated `[VOICE]` tags. Automatically bypasses system proxies for loopback addresses (`trust_env=False`) and silently falls back to text when offline or timed out.
- **Member Alias Registry**: Manage preferred display names, alternate aliases, group cards, QQ nicknames, notes, and per-group overrides, with automatic unaliased member discovery and one-click export to LivingMemory `identity_aliases`.
- **Standalone Web Console**: Native AstrBot plugin view featuring an overview dashboard, live probability simulator, prompt assembly workbench, proactive preview/test-send, voice window controls & live audio preview, global config search, and hot-reload saving.

---

## Architecture

```text
astrbot_plugin_hsi_group_chat/
├── main.py                # AstrBot lifecycle, event orchestration, and commands
├── page_api.py            # Web Console backend API
├── _conf_schema.json      # Declarative config schema & defaults
├── metadata.yaml          # Plugin metadata & Web View declaration
├── core/                  # Pure domain logic & engines (unit-tested)
│   ├── filter_pipeline.py     # Deterministic filters, emoji decay, directed dialogue & poke parsing
│   ├── probability_engine.py  # Explainable probability, fatigue, density & silence engine
│   ├── decision_ai.py         # Lightweight room-reading decision LLM & trace ring buffer
│   ├── concurrency.py         # Smart burst message merger
│   ├── context_store.py       # Pending cache, speaker-grouped rendering, quotes & history commit
│   ├── reply_bridge.py        # Late prompt restoration & third-party block preservation
│   ├── segmenter.py           # Rule-based reply segmentation & typing-delay pacing
│   ├── post_processor.py      # Emotion tracking, similarity dedupe, typos & typing delay
│   ├── private_chat.py        # Private chat permissions, semantic debounce, time & quiet cues
│   ├── proactive.py           # Proactive group/DM scheduler, thought parser & guardrails
│   ├── topic_feeds.py         # Trending feeds & custom RSS/Atom fetcher/filter
│   ├── voice_engine.py        # Voice window state machine & OpenAI-compatible TTS client
│   ├── alias_manager.py       # Member alias registry, mention rendering & LivingMemory export
│   └── config.py              # Schema validation & hot-reload config wrapper
├── pages/console/         # Zero-build vanilla HTML/CSS/JS Web Console
└── tests/                 # Automated unit & integration tests
```

---

## Installation

### Requirements
- **AstrBot `>= 4.24.0`**

### Option 1: Install via GitHub URL in AstrBot WebUI (Recommended)
1. Open AstrBot WebUI → **Plugins** → **Install Plugin**.
2. Paste the repository URL and confirm:
   ```text
   https://github.com/hsiler/astrbot_plugin_hsi_group_chat
   ```
3. Reload or restart AstrBot, then open **Hsi 群聊增强** from the plugin views sidebar.

### Option 2: Manual Git Clone
```bash
cd <AstrBot-root>/data/plugins
git clone https://github.com/hsiler/astrbot_plugin_hsi_group_chat.git astrbot_plugin_hsi_group_chat
```
Restart AstrBot and enable the plugin in Plugin Management.

---

## Quick Start

1. **Open the Web Console**: Navigate to **Hsi 群聊增强** in AstrBot's sidebar. Click **Save & Hot-Reload** in the top-right to apply changes immediately without restarting.
2. **Set Scope**: Configure your group allowlist under **Filters & Concurrency** (leave empty to enable for all groups).
3. **Tune Room-Reading**: Optionally assign a fast, low-cost decision provider under **Room-Reading & Rhythm**, and test different message scenarios in the built-in **Live Probability Simulator**.
4. **Preview Before Enabling Proactive Features**: Both **Proactive Group Chat** and **Private Companionship** are disabled by default. Customize prompts, keywords, and topic pools for your bot's persona, and use **Preview (No Send)** before turning them on.
5. **Manage Aliases**: Once members start chatting, open **Member Aliases** to bind display names, notes, or per-group overrides.

---

## OpenAI-Compatible TTS Setup

Voice mode targets the standard OpenAI TTS endpoint (`POST {api_base_url}/audio/speech`) and works out of the box with:

- Official OpenAI TTS (`https://api.openai.com/v1`, `model: tts-1` / `tts-1-hd`, `voice: alloy`, etc.)
- Self-hosted OpenAI-compatible TTS servers (Fish Speech, GPT-SoVITS, CosyVoice, Kokoro, Edge-TTS OpenAI proxies, etc., e.g. `http://127.0.0.1:8000/v1`)

**Steps**:
1. Go to **Voice Mode → Strategy & Connection** in the console and configure `api_base_url`, `api_key` (optional for local servers), `model`, and `voice`, then save.
2. Switch to **Live Probability & Control**, click **Check Connectivity** (probes `/health` and automatically falls back to `/models`), and test playback in **Online Voice Test**.
3. Toggle the master **Voice Mode** switch at the top once audio playback works.

**Built-in Safeguards**:
- **Loopback Proxy Bypass**: Uses `trust_env=False` for `127.0.0.1` / `localhost` / `::1` so local TTS bypasses system HTTP proxies, while remote cloud URLs honor system proxy settings.
- **Silent Fallback**: If the TTS server is offline, times out, or errors, daily counters roll back and the reply seamlessly falls back to text (with segmentation). Voice prompt cues are automatically hidden when offline.
- **Spoken Guardrails**: Strips code blocks, long URLs, `&&tag&&` meme markers, and parenthetical stage directions; skips oversized text or structured lists; splits `Record` and `Image` packets for QQ/OneBot compatibility.

---

## Compatibility Notes

1. **Avoid Double Segmentation**: When using this plugin's built-in segmenter, disable AstrBot's native `segmented_reply` and other segmentation plugins (`smart_segment_reply`, `custome_segment_reply`). The console automatically warns if a conflict is detected.
2. **LivingMemory Integration**:
   - `post_decision` (default): Saves tokens during room-reading and preserves native LivingMemory injection during replies.
   - `pre_decision`: Also recalls scoped memories during the decision step.
   - Export member aliases directly via **Copy LivingMemory Format** on the Aliases page.
3. **Meme Plugins (e.g. `meme_manager`)**: Preserves `<!-- ...:start --> ... <!-- ...:end -->` prompt blocks and `&&tag&&` markers during segmentation and deduplication.
4. **Commands**:
   - `/cr_status`: Show the current group's rhythm status, pending cache count, and tracked emotion.
   - `/cr_reset`: Reset the current group's rhythm state and pending cache.

---

## Running Tests

```bash
pytest
```

---

## License

Released under the [MIT License](LICENSE).
