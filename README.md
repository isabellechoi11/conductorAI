# ConductorAI Take Home Project
## Extracting Largest Numbers from PDF

This code parses PDFs and identifies:
- The largest raw numerical value
- The largest adjusted numerical value after applying any scales or units denoted in the PDF

## Installation

1. Clone the repository
```bash
git clone https://github.com/isabellechoi11/conductorAI.git
cd conductorAI
```

2. Install dependencies with:
```bash
pip install -r requirements.txt
```

3. Run the script:
```bash
python3 number_parser.py path/to/file.pdf
```
For example, when working within this repository, you can run:
```bash
python3 number_parser.py FY25_Air_Force_Working_Capital_Fund.pdf
```