# Contributing

Community feedback and improvements are welcome!

## Ways to Contribute

1. **Suggest new scorecard criteria or domain updates**: Open an Issue describing the criterion, recommended owner (`Vendor` or `Internal Owner`), whether it should be a mandatory gate or scored item, and what verification evidence should be required.
2. **Report formula bugs or edge cases**: Open an Issue with the template name, tab/cell reference, sample inputs, and expected vs. actual result.
3. **Share a remix or new template**: Fork the repository, add your `.xlsx` export to `downloads/` and update `README.md`, then open a Pull Request.

## Guidelines for Contributions

- **Keep everything vendor-neutral and org-neutral**: Do not include employer-specific internal processes, proprietary questions, or hardcoded single-vendor tech stacks.
- **No personal data**: Use clearly labeled generic sample figures only.
- **Preserve formula compatibility**: Prefer standard Google Sheets / Microsoft 365 functions and verify zero `#REF!`, `#NAME?`, `#VALUE!`, or `#DIV/0!` errors before submitting.
