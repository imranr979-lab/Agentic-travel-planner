# Getting Started

## Prerequisites
- Python 3.11 to 3.13 recommended (newer versions may lack prebuilt wheels for some packages)
- API keys: **Groq** (required), **Tavily** and **OpenWeather** (for live data)
- A PostgreSQL database (or use the in-memory checkpointer for local runs)

## Install
```bash
git clone https://github.com/imranr979-lab/Agentic-travel-planner.git
cd Agentic-travel-planner
python -m venv .venv
.venv\Scripts\activate          # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
```

## Configure
Create a `.env` file in the project root (never commit it):
```env
GROQ_API_KEY=gsk_...
TAVILY_API_KEY=tvly-...
OPENWEATHER_API_KEY=...
DATABASE_URL=postgresql://user:password@host:5432/dbname
# Local run without a database:
CHECKPOINTER=memory
```
All options are listed in [Configuration](Configuration). New OpenWeather keys can take a short time to activate.

## Run
```bash
python app.py
```
Open http://127.0.0.1:8000. The status badge turns green when `/health` responds.

## Try it
1. Click an example chip (for example *Japan Trip*) or type a request such as *Plan a 5 day trip to London for 2 people under $4000*.
2. Watch the supervisor's execution plan and the agent progress.
3. Review the draft, then **Approve** or **Request changes**.

## Run the tests
```bash
python -m pytest tests -q                 # no keys needed (mock mode)
python -m evals.offline                   # offline evaluation, mock mode
```
See [Evaluation](Evaluation).
