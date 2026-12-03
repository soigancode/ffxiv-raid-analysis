# Reading a pull report

## What caused the wipe?

Read the callout beside the encounter name for the cause followed by the damage it caused. “Debuffs ended too early” means the earlier vulnerability was still active and the same players survived with wider spacing on a comparable clear. Expand the pull for the cleanse times and remaining vulnerability.

For a lethal cast, the expanded pull shows who cast it, how many players it hit and any deaths traced to a later debuff.

On a missed tower, “usually” names a player who repeatedly soaked the corresponding tower on other pulls in that report. Expand the pull to see the wave and the number of matching soaks.

## Reading the map

Mechanic maps are listed newest first within each pull. Select a timestamp in the callout to open that moment on its map.

- A red **!** marks a death or a supported mistake. A yellow **!** marks an avoidable hit the player survived.
- The party list shows the latest known HP and active debuff timers. An indented line shows when a later hit landed and how HP changed. A cross marks a player at zero HP or with a recorded death.
- An expanding ring illustrates where contact may have removed a debuff. The solver checks that explanation against other pulls. Gaps between position samples can leave the exact crossing unknown.
- On a tower wave, crosshairs mark the tower centres and a gold diamond marks the boss. The shaded ring shows the estimated range for the tower edge. **Show log positions** displays recorded positions on the selected wave.
- **Target** identifies whom the tower selected. The hit count uses recorded damage events, including hits that cost the player zero HP. “At least” means the log confirms those hits and leaves the total uncertain.
- When a replay puts an unhit player inside an AoE, the dot can show a possible dodge. A note beneath the affected map explains the uncertainty. Select **Show log positions** to inspect the recorded samples and cast outcomes.

## Encounter knowledge across batches

Open **Encounter knowledge** to see which ability timings, attack and debuff pairs, or circle speeds match earlier batches. Echo and non-Echo have separate summaries. Explaining a player's death still requires evidence from the current report.

For the calculations, see the [wipe analysis](../src/raid_analysis/engine.py), [expanding-circle model](../src/raid_analysis/mechanics/radial_model.py) and [encounter summaries](../src/raid_analysis/mechanics/encounter_knowledge.py).
