# UI Reference Notes

These references informed the standalone browser interface. They are interaction and information-hierarchy references; no external brand assets or code are included.

| Reference | Observation | Design decision |
|---|---|---|
| [Firefox mobile](https://www.mozilla.org/firefox/browsers/mobile/) | Familiar address bar, tab strip, and touch navigation | Use recognizable browser controls and keep the sample page viewport central. |
| [Safari user guide](https://support.apple.com/guide/iphone/browse-the-web-iph1fbef4daa/ios) | Compact browser chrome and one-handed mobile controls | Put persistent navigation within easy reach on narrow screens and account for safe areas. |
| [Selkies](https://github.com/selkies-project/selkies) | Remote media/control is a separate subsystem | Show the remote session as unavailable; the UI demo does not simulate a working stream. |

## UI-001 direction

Use a quiet charcoal surface with restrained violet accents, system fonts, familiar browser chrome, clear status text, and visible keyboard focus. Keep motion minimal and honor reduced-motion preferences. The only page content in this demo is synthetic and local. It does not navigate to arbitrary websites.

## Scope

UI-001 establishes app structure and the local interface foundation. Authentication, real profiles, history isolation, session lifecycle, browser engine, and media transport are future reviewed work.
