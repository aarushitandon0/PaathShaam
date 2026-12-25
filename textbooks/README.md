# Textbooks

Drop the official textbook PDFs here and describe each one in `textbooks.json`.
The PDFs are **not committed** - `.gitignore` keeps `textbooks/*.pdf` out of git,
because NCERT and the state boards publish them under their own terms.

```
textbooks/
├── textbooks.json                      # class + subject + language -> file
├── class3-hindi-rimjhim.pdf            # you add this
├── class3-marathi-balbharati.pdf       # you add this
└── .cache/                             # extracted pages, written by the app
```

## Getting the real NCERT Class 3 Hindi PDF

NCERT publishes every textbook as a free PDF. There is no login and no form.

1. Open **https://ncert.nic.in/textbook.php**.
2. In the three dropdowns choose **Class III**, then **Hindi**, then the book
   (Class 3 Hindi is **रिमझिम / Rimjhim** in the older series and **वीणा / Veena**
   in the 2024 NCF series - pick whichever one the school actually uses, and
   check the cover against the child's copy).
3. Press **Go**. The next page lists the book's contents: a **Download complete
   book** link at the top and one link per chapter below it.
4. Download either the complete book or the single chapter you need. The files
   are plain PDFs (the complete book sometimes arrives as a ZIP of per-chapter
   PDFs; unzip it and use the chapter you want).
5. Save it in this folder and put its filename in `textbooks.json`.

Mirrors of the same files: **https://epathshala.nic.in** (NCERT's own e-reader,
also offers per-chapter PDFs) and the **DIKSHA** portal for state-board books.
Maharashtra's Balbharati books are at **https://ebalbharati.in**.

> NCERT's own download page is the source of truth for the exact file names.
> They are short codes such as `cehn1dd.zip` / `cehn101.pdf`, and the codes
> change between editions, so copy the link from the page rather than guessing.

## Page numbers

A teacher says "page 32" meaning the number **printed on the page**. A PDF's
first page is not always printed page 1:

| What you downloaded | `first_printed_page` |
| --- | --- |
| The complete book, starting at its cover or printed page 1 | `1` |
| A chapter PDF whose first page is printed `28` | `28` |

`python -m paathshaam.passage --book "Class 3 Hindi" --page 32` then reads the
right sheet of paper. If a book's front matter throws the count off, check it
once with `--pdf-page`, which takes the PDF's own page number instead, and then
fix `first_printed_page` so the teacher never has to think about it again.

## Each field in `textbooks.json`

| Field | Meaning |
| --- | --- |
| `id` | Short slug. Used for the cache folder, so keep it stable |
| `name` | What `--book` takes, and what the teacher's page shows |
| `class_number` | 3 for Class 3. Used when the teacher says only "Class 3B, page 32" |
| `subject` | "Hindi", "Marathi", "English" |
| `book_title` | The book's own name, for the teacher's page |
| `language_code` | BCP-47, e.g. `hi-IN`, `mr-IN`. Passed to Document AI and to the call |
| `file` | The PDF's filename inside this folder |
| `first_printed_page` | The page number printed on the PDF's first page |
| `aliases` | Other ways a teacher might name the book, in any script |
