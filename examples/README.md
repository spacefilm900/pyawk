# Examples

Three small AWK programs, each with sample input. Every `.awk` file starts
with a comment explaining what the program does and how AWK runs it.
The comments cover the implicit loop over input lines, the fields `$1`..`$NF`,
`NR`, arrays and the `END` block.

Run them from the repository root. Use `python3`, or `.venv/bin/pyawk`
after you install as the main README describes:

| Program | What it does | Command |
|---|---|---|
| `sum.awk` | For each line, adds up the fields that are numbers and prints `line N: total` | `python3 -m pyawk -f examples/sum.awk examples/sum.in` |
| `medals.awk` | Reports each word containing `GOLD` (WINNER) or `SILVER` (RUNNER-UP), with its line number | `python3 -m pyawk -f examples/medals.awk examples/medals.in` |
| `reverse.awk` | Prints the lines last to first, with the words on each line reversed too | `python3 -m pyawk -f examples/reverse.awk examples/reverse.in` |

Each program is ordinary POSIX AWK, so a system awk should print the
same output. Different machines use different programs for `awk`, so this comparison is only a convenience. Run it in Bash:

```bash
for f in sum medals reverse; do
  diff <(python3 -m pyawk -f examples/$f.awk examples/$f.in) \
       <(awk -f examples/$f.awk examples/$f.in) && echo "$f: same"
done
```
