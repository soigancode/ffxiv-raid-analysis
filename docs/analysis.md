# Reading a pull report

## What caused the wipe?

Read the callout beside the encounter name. “Cleansed too early” means the earlier vulnerability was still active and the same players survived with wider spacing on a comparable clear. Expand the pull for the cleanse times and remaining vulnerability, when known.

The report names whose cleanse triggered a lethal hit when the events support that link. Sometimes the log identifies only the killing attack and the wipe cause stays unknown.

## Reading the map

Select a timestamp in the callout to open that moment on the map.

- A red **!** marks a death or a supported mistake. A yellow **!** marks an avoidable hit the player survived.
- The party list shows the latest known HP and active debuff timers. An indented line shows when a later hit landed and how HP changed. A cross marks a player at zero HP or with a recorded death.
- An expanding ring illustrates where contact may have removed a debuff. The solver checks that explanation against other pulls. Gaps between position samples can leave the exact crossing unknown.
- When a replay puts an unhit player inside an AoE, the dot can show a possible dodge. **Show log positions** reveals the recorded samples. Exit status `3` means the HTML report is available and **AoE sampling details** links to a disputed cast.

## Encounter knowledge across batches

Open **Encounter knowledge** to see which ability timings, attack and debuff pairs, or circle speeds match earlier batches. Echo and non-Echo have separate summaries. Explaining a player's death still requires evidence from the current report.

For the calculations, see the [wipe analysis](../src/raid_analysis/engine.py), [expanding-circle model](../src/raid_analysis/mechanics/radial_model.py) and [encounter summaries](../src/raid_analysis/mechanics/encounter_knowledge.py).
