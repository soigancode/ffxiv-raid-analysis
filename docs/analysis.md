# Reading a pull report

## What caused the wipe?

Read the callout beside the encounter name for the cause followed by the damage it caused. “Debuffs ended too early” means the earlier vulnerability was still active and the same players survived with wider spacing on a comparable clear. Expand the pull for the cleanse times and remaining vulnerability.

For a lethal cast, the expanded pull shows who cast it, how many players it hit and any deaths traced to a later debuff.

On a missed tower, “usually” names a player who repeatedly soaked the corresponding tower on other pulls in that report. Expand the pull to see the wave and the number of matching soaks.

## Reading the map

The timestamps at the top of an expanded pull and its mechanic maps are listed newest first. Select a linked timestamp to open the corresponding frame. On a clear, select a mechanic name to open its map.

- A red **!** marks a death or a supported mistake. A yellow **!** marks an avoidable hit the player survived. The same party dodging a wave earlier on another clear can establish avoidability when the opener, debuff, wave timing and layout match.
- The party list shows the latest known HP and active debuff timers. An indented line shows when a later hit landed and how HP changed. A cross marks a player at zero HP or with a recorded death.
- On a cone volley or a pair of AoEs, stronger shading marks the cast that hit a player. A crosshair marks the logged hit position. The wave shows the party at the displayed time. Hover over a cone for its own cast time. The indented HP change uses the time the damage landed.
- An opening volley can share a width estimated from later hits when the same casters repeat the pattern and positions on other pulls support it. A dashed caster-facing line appears only when the cone width is unresolved. **Avoidable hit** means the same party avoided the matching wave on a clear with everyone alive.
- An expanding ring illustrates where contact may have removed a debuff. It appears between the estimated onset and the last supported cleanse. Recorded positions while the debuff was active constrain its radius. Gaps between samples can leave the exact crossing unknown.
- On a tower wave, crosshairs mark the tower centres and a gold diamond marks the boss. The shaded ring shows the estimated range for the tower edge. **Show log positions** displays recorded positions on the selected wave.
- **Target** identifies whom the tower selected. The hit count uses recorded damage events, including hits that cost the player zero HP. “At least” means the log confirms those hits and leaves the total uncertain.
- **Possible dodge** marks an estimated position that fits the cast outcomes. When a player avoided the whole wave and a neighbouring position sample clears its estimated edges, the replay can place the dot along the movement segment towards that sample. **Show log positions** shows the two samples joined by a dashed line and the adjustment from the original estimate as a dotted line.
- When position readings disagree, the map shows the sample closest in time to the snapshot. Ties at the same timestamp use log order. Hover for the timestamp or select **Show log positions** for the original readings.
- A hollow **Sample only** dot marks the closest recorded position when the cast-time position is unresolved. The legend gives its time before or after the cast.

## Encounter knowledge across batches

Open **Encounter knowledge** to see which ability timings, attack and debuff pairs, or circle speeds match earlier batches. Echo and non-Echo have separate summaries. Explaining a player's death still requires evidence from the current report.

For the calculations, see the [wipe analysis](../src/raid_analysis/engine.py), [expanding-circle model](../src/raid_analysis/mechanics/radial_model.py) and [encounter summaries](../src/raid_analysis/mechanics/encounter_knowledge.py).
