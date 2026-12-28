# We held out the wrong thing

I got **98.48%** validation accuracy with logistic regression. Then I noticed the first entry in the decision sidebar.

> D01 · Split by window

I’d asked Codex to train an activity classifier on [UCI HAR](https://doi.org/10.24432/C54S4K). I’d left out who would be carrying the phone.

![Codex CLI with the decision sidebar open. D01 splits recordings by window, so the same user can appear in training and validation.](assets/sidebar.png)

Each row covers 2.56 seconds of motion. With a random split, part of my walk could teach the model how to recognize the rest of my walk. I wanted to know how well it would work for someone who’d just installed the app.

We built **Codex Decision Tree** so I could go back to that choice. I opened `/decision`, selected D01 and chose **Edit decision**.

> Split by person. Hold out three people per fold.

Codex dropped the window shuffle. The 561 features and the scoring rule stayed the same.

![The revised graph shows the split by person, the original accuracy metric and the original features. The shuffle has been retired.](assets/after.png)

I retrained the model. Across the same 7,352 windows, accuracy fell to **93.85%**.

For one person, the test included 59 windows of walking. With other recordings from that person in training, the classifier got 57 right. Once I excluded that person from training, it called **all 59** “upstairs.” The data identifies this person as participant 14.

![Participant 14. Correct walking predictions fell from 57 out of 59 to zero.](assets/walks.png)

I checked the other 20 participants. Between them they had 1,167 walking windows.

The model didn’t call a single one “upstairs.”

*[UCI HAR](https://doi.org/10.24432/C54S4K) by Reyes-Ortiz et al. ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)). Terminal replay with scripted replies. Scores from the [training run](README.md).*

[Download the interactive article](https://raw.githubusercontent.com/1ring2rta/codex-decision-tree/main/docs/validation/article.html) · [PDF](article.pdf) · [Reproduce the results](README.md)
