# Choosing type in Folio

Start with the text and the reader. Use two families, then vary weight and spacing before introducing another. Keep body lines around 60 to 75 Latin characters or 28 to 38 full-width characters. Check the final page at reading size.

| Purpose | Body | Headings and labels |
| --- | --- | --- |
| Literary edition | EB Garamond | Alegreya Sans |
| Long research report | Vollkorn | Inter |
| Bilingual edition | Noto Serif CJK TC | Noto Sans CJK TC |
| Charts and tables | Lato | Space Grotesk |
| Technical manual | TeX Gyre Pagella | Inter, with JetBrains Mono for code |
| Accessible handout | Atkinson Hyperlegible | Atkinson Hyperlegible Bold |
| Scholarly mathematics | Latin Modern Roman | Latin Modern Math |

For Chinese select the appropriate TC or SC family. For Japanese and Korean use JP and KR. Font support and OCR language are independent. Check uncommon characters, punctuation, italics and numeric alignment on actual pages.

## Compare families

Run these commands in the worker. The specimen helper checks each requested family and its character map. Font coverage alone cannot verify shaping, line breaks or readability.

```sh
folio-fonts --list
folio-fonts type.png
folio-fonts titles.png --sample 'Chapter 4   The archive   1932' --family Vollkorn --family Inter
folio-fonts titles-tc.png --sample '第四章 典藏與閱讀' --family 'Noto Serif CJK TC' --family 'Noto Sans CJK TC'
fc-list -f '%{family[0]}  %{style[0]}\n' | sort -u
```

## Produce and check

Use XeLaTeX with fontspec for OpenType. For Chinese paragraph layout use xeCJK and set the CJK font explicitly. Set the font family directly in Matplotlib or SVG. Supply a source line, units and descriptive labels. Distinguish series with symbols as well as color.

Inspect the PDF with pdffonts and pdftotext. Check that fonts are embedded, search works and figures have legible labels. Render sample pages with pdftoppm and review them for clipped text or missing glyphs. Consult the relevant package notice under /usr/share/doc before distributing fonts.
