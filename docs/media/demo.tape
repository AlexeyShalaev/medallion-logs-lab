# Demo for the talk: one real run of the short scenario, then a walk through its output.
# Run from the repository root: vhs docs/media/demo.tape
# On Linux set LAB_UID and LAB_GID first (see README), the recording inherits them.

Output docs/media/demo.gif
Output docs/media/demo.mp4

Require docker

Set Shell "bash"
Set FontSize 20
Set Width 1480
Set Height 800
Set Padding 28
Set LineHeight 1.15
Set TypingSpeed 70ms
Set Theme { "name": "medallion", "background": "#0E1116", "foreground": "#F2EEE6", "cursor": "#E9B949", "selection": "#262C35", "black": "#0E1116", "red": "#E8705A", "green": "#9BC48A", "yellow": "#E9B949", "blue": "#7AA2C8", "magenta": "#C792C8", "cyan": "#7CC0C4", "white": "#C3CCD6", "brightBlack": "#A9B1BC", "brightRed": "#E8705A", "brightGreen": "#9BC48A", "brightYellow": "#E9B949", "brightBlue": "#7AA2C8", "brightMagenta": "#C792C8", "brightCyan": "#7CC0C4", "brightWhite": "#F2EEE6" }
Set WaitPattern /\$\s*$/

# Build the image off camera, so the video shows the run and not the build.
Hide
Type "export PS1='$ '; docker compose build -q && clear"
Enter
Wait@10m
Show

Sleep 1s
Type "docker compose run --rm lab run --small"
Sleep 700ms
Enter
Wait+Screen@3m /Отчёт: data\/report\.html/
Sleep 1s

# Chronology at the top of the output.
ScrollUp@15ms 60
Sleep 6s
# Hours table.
ScrollDown@40ms 10
Sleep 6s
# Volumes.
ScrollDown@40ms 8
Sleep 6s
# Back to the end: seven PASS.
ScrollDown@15ms 60
Sleep 8s
