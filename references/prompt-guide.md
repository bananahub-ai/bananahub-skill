# Prompt examples

Start with the user's request. Add a detail only when it resolves ambiguity, explains the use, or prevents a likely mistake. Keep natural phrasing in the original language. No fixed length, keyword list, language switch, or style profile is required.

| Request | Useful wording or action |
|---|---|
| 一只橘猫趴在键盘上打盹 | Use unchanged. |
| 首页横幅，咖啡，左侧要排标题 | 横幅右侧是一杯手冲咖啡，左半边留干净桌面供后期排标题。 |
| Poster with approved copy | Set “OPEN 09:30” above the doorway. No other lettering. Check the colon and digits at display size. |
| Edit the chair fabric | Change only the fabric on the chair in image 1. Use image 2 for weave and color. Keep the legs, camera angle, room, and shadows. |
| 图里要讲清楚系统架构 | Read the supplied sources. List the actual edges and labels first. Use SVG or diagram code if precise topology is essential. |
| Same layout, different product | Use the approved layout as a reference. Specify which product to replace and which original attributes to preserve. |

## When precision matters

- Put literal copy in quotes, include its location, and keep spelling, punctuation and units. For long or legally fixed text, reserve space and typeset it separately.
- Name the role of each reference. A mask localizes the request. If unchanged pixels are essential, composite the edited area into the original and compare the preserved region.
- A transparent checkerboard drawn in the image is opaque. Inspect the alpha channel and edges against light and dark backgrounds.
- For follow-up edits, start from the accepted file and describe the requested changes together. When diagnosing a failure, vary one factor at a time.

For `optimize`, return a ready-to-use prompt. Give alternatives only when requested or when the choice genuinely changes the composition. Do not call an image provider.
