# LSU DegreePath

DegreePath converts LSU's published General Catalog degree pages into interactive semester flowcharts. The semester order comes from LSU's own curriculum plan; course pages supply prerequisite and co-requisite text, and numbered catalog footnotes supply degree-specific elective choices.

## Run the interactive server

```powershell
python -m pip install -r requirements.txt
python -m uvicorn python.server:app --reload
```

Open `http://127.0.0.1:8000`. The server loads every bachelor's degree name into the dropdown. When a student selects a degree that is not cached yet, the browser requests that program from the backend. The backend scrapes its semester plans, course prerequisites, co-requisites, and elective groups, adds the result to the runtime cache at `data/catalog.json`, and returns the flowchart.

Programs are listed alphabetically. The planner attempts to rebalance each catalog sequence into eight semesters with 12–18 listed credits per semester while preserving catalog course order and keeping parsed co-requisites together. If a degree has fewer than 96 or more than 144 listed credits, or cannot be partitioned safely, the page keeps the published sequence and explains why the eight-semester constraint is not feasible.

LSU may challenge direct HTTP requests, so the backend automatically falls back to Playwright. Install a browser once for local development if Microsoft Edge is unavailable:

```powershell
python -m playwright install chromium
```

## Public deployment

The included `Dockerfile` installs Chromium and its Linux system dependencies. Build and run it with:

```bash
docker build -t lsu-degreepath .
docker run --rm -p 8000:8000 -v degreepath-data:/app/data lsu-degreepath
```

Deploy the image to a service that supports long-running containers and writable persistent storage. Mount persistent storage at `/app/data`, or replace the JSON cache with a database before running multiple server replicas.

The scrape endpoint accepts only IDs from LSU's discovered program index, serializes new scrape jobs, and returns cached programs immediately. This prevents visitors from using it to fetch arbitrary URLs and avoids duplicate scraping within one server process.

## Optional batch refresh

The original command-line workflow remains available for scheduled refreshes:

```powershell
python python\scraper.py
```

The checked-in `catalog.json` contains General Business, Computer Science, and Biological Sciences from catalog 35 as a representative dataset. Run the unfiltered scraper to populate the selector with every supported bachelor's plan.
