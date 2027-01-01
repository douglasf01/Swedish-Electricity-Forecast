# Swedish Electricity Forecast

Every morning this service forecasts tomorrow's electricity price and consumption, hour by
hour, for Sweden's four bidding zones (SE1 to SE4). Each forecast comes with an interval that
should hold 90 % of the outcomes. When the outcomes arrive, the forecast is scored against a
naive forecast, and the score is stored once and never revised.

A new model is trained about once a week. It first runs in the shadow of the model in use and
replaces it only if it scored better on the same days.

Live page: https://elforecast-api.salmonflower-80e2ff49.norwayeast.azurecontainerapps.io (on
Azure since 1 January 2027). The daily job is a Databricks job on Delta tables, with the data
steps in PySpark, set to start at 10:15 Swedish time. The service ran on Google Cloud for its
first days, from 30 December 2026, and its record was carried over at each move.

## How it works

One job runs every morning before 12:00 Swedish time, when the bids for tomorrow close:

```
ENTSO-E ────> prices, consumption, ──┐
              load forecast          ├──> SQLite ──> features ──┬──> champion ───> published forecast
Open-Meteo ─> weather forecast ──────┘                          └──> challenger ─> shadow forecast

next mornings:  outcomes arrive ──> scores ──┬──> drift checks ──> alerts
                                             └──> champion against challenger ──> promote or reject
```

1. Fetch new prices, yesterday's consumption, the grid operator's load forecast for tomorrow
   and the weather forecast.
2. Score every earlier forecast whose outcomes are complete.
3. Check for drift in the inputs, the errors and the intervals, and that the load forecast
   for tomorrow has been published.
4. Judge the challenger once it has been scored on five days next to the champion.
5. Train a new challenger when there is none.
6. Forecast tomorrow with both models. Only the champion's forecast is published.
7. Write `state.json`, which the web page and the API read.

The web service holds no model. It serves the page and that one file, so it can stop when
nobody visits.

The diagram shows the store of a local run, one SQLite file. The live service runs the same
steps on Delta tables, see [The same run on Delta tables](#the-same-run-on-delta-tables).

## What keeps the scores honest

- **Only what was known.** A forecast for day D+1 is issued in the morning of day D. Then
  prices are known to the end of day D and consumption to the end of day D-1, because ENTSO-E
  publishes it about an hour behind. Every lagged input is checked against those limits, and
  a test replaces all later data with nonsense and verifies that no input changes, including
  on the days when the clocks change.
- **Only what is published in time.** EU rules set when each series must be out. The grid
  operator's load forecast for a day is due at 10:00 the day before, two hours before the
  bids close, so the consumption model uses it. Its wind and solar forecast is only due at
  18:00, after the bids close, so no model uses it for the next day. On 29 December 2026 at
  14:40 the load forecast for the 30th was out and the wind and solar forecast was not. A
  daily check raises an alert if the load forecast is missing when the forecast is issued.
- **Weather as it was forecast.** The models train on what the weather forecast said two days
  ahead of each hour, taken from an archive of old forecasts, never on the weather that
  turned out. The live forecast uses the current weather forecast, which is about a day
  fresher, so live inputs are at least as good as the ones in training.
- **Before the bids close.** A run that starts after 12:00 marks its forecasts as late. They
  are shown on the page but never scored.
- **Written once.** A forecast that is stored is never replaced, and neither is a score.
  Later corrections of the consumption figures cannot move the record.
- **A naive forecast to beat.** For prices it is the same hour of the last known day. For
  consumption it is the same hour one week earlier. Both were fixed before the first score.
- **A professional forecast to beat.** The backtest also compares the consumption forecast
  with the grid operator's own day-ahead forecast.
- **Backtest and live record apart.** The backtest below is a rehearsal on past days. The
  page shows it in its own table, separate from the live scores.

## The model

One LightGBM model per quantile (5 %, 50 % and 95 %) and target, shared by the four zones.

- **Predicts the change from a recent level.** The price model predicts the difference from
  yesterday's mean price on an asinh scale, and the consumption model the difference from the
  mean of the last known week on a log scale. The lagged inputs are expressed the same way.
  A tree model cannot predict beyond the range it has seen, and prices in southern Sweden
  roughly doubled in November 2026. A model of absolute prices trained to the end of
  September was 44 % worse than the naive forecast in SE4 in the weeks after. The relative
  model was 12 % better.
- **Calibrated intervals.** The raw 5 % and 95 % quantiles are moved by a fixed amount per
  zone so that the interval held 90 % of the outcomes on the last 28 days, which a first fit
  had not seen (conformalized quantile regression). The final fit then uses all days.
- **Inputs:** hour, weekday, Swedish holidays, season, lagged prices and consumption, and
  forecasts of temperature, wind and sun for each zone, plus wind and sun in northern
  Germany, which move the prices in the south. The price model also gets tomorrow's wind and
  temperature forecast as a change from today's. The consumption model also gets the grid
  operator's load forecast and how far that forecast was off on the last known day.
- **Inputs that were tried and left out.** Neighbouring countries' prices, yesterday's
  nuclear, wind and hydro output and the load forecast did not lower the price error. See
  [Choosing the inputs](#choosing-the-inputs).

## Champion and challenger

| Step | Rule |
| --- | --- |
| Train | A challenger is trained when there is none and there are days the champion has not seen |
| Shadow | Both models forecast every day. The challenger's forecasts are stored but not published |
| Judge | After 5 days scored for both, the lower mean pinball loss on those days wins |
| Promote | The winner becomes or stays champion. The loser's files are deleted, its log entry stays |
| Hurry | While an alert on the champion's errors is active, 3 shared days are enough |

## Drift checks

| Check | Alert when |
| --- | --- |
| Inputs | More than 25 % of the last week's values of an input lie outside the 1st to 99th percentile of the training data |
| Load forecast | The grid operator's load forecast covers less than 90 % of tomorrow's hours when the consumption forecast is issued |
| Against naive | The error over the last 7 scored days is above the naive forecast's |
| Error level | The error over the last 7 scored days is more than 1.5 times the error over the 28 days before |
| Intervals | The 90 % interval held less than 80 % or more than 97 % of the outcomes over the last 14 scored days |

Alerts are shown on the page, written to the model log and logged as warnings.

## Backtest

A walk-forward rehearsal over 52 weeks, from 2025-12-30 to 2026-12-28, run on 2026-12-29.
Every Monday the models were refitted on what was known that morning and then forecast the
next seven days, one day at a time, each with the inputs it would have had.

| | Mean error | Naive forecast | Error lower by | Outcomes inside the 90 % interval |
| --- | ---: | ---: | ---: | ---: |
| **Price, all zones** (EUR/MWh) | **20.5** | **31.6** | **35 %** | **89.1 %** |
| Price, SE1 | 16.2 | 25.8 | 37 % | 88.6 % |
| Price, SE2 | 17.1 | 27.2 | 37 % | 89.0 % |
| Price, SE3 | 20.8 | 33.0 | 37 % | 89.0 % |
| Price, SE4 | 28.0 | 40.4 | 31 % | 89.6 % |
| **Consumption, all zones** (MWh/h) | **180** | **351** | **49 %** | **89.7 %** |
| Consumption, SE1 | 131 | 196 | 33 % | 89.6 % |
| Consumption, SE2 | 215 | 318 | 32 % | 89.7 % |
| Consumption, SE3 | 252 | 653 | 61 % | 88.9 % |
| Consumption, SE4 | 123 | 236 | 48 % | 90.6 % |

Each row covers 8,736 hours per zone. The mean error is the mean absolute error of the median
forecast.

The consumption forecast against the grid operator's own day-ahead forecast, on the same hours:

| | This model | Grid operator | Error lower by |
| --- | ---: | ---: | ---: |
| **All zones** (MWh/h) | **180** | **207** | **13 %** |
| SE1 | 131 | 131 | 0 % |
| SE2 | 215 | 253 | 15 % |
| SE3 | 252 | 273 | 8 % |
| SE4 | 123 | 171 | 28 % |

What the tables hide:

- **Weeks lost.** The price model lost to the naive forecast in 2 of 52 weeks (late May and
  late October 2026). The consumption model lost to the naive forecast in none and to the
  grid operator's forecast in 5.
- **The model leans on the grid operator.** Its forecast is the consumption model's strongest
  input, so the 13 % is what the model adds on top of it, not an independent result. In SE1
  it adds nothing.
- **Consumption in the north is a noisy figure.** ENTSO-E's load for SE1 and SE2 changes
  three to five times as much from hour to hour as the metered consumption that eSett
  publishes, and correlates only 0.7 to 0.85 with it. No model can forecast that noise, so
  the errors there are large next to the consumption. See Limits.
- **Faulty outcomes are scored as they are.** On 28 March 2026 ENTSO-E's load was more than
  twice the usual in SE1 and three times in SE2 and half the usual in SE4. That day alone
  gives 19 of the 88 worst hours in SE1 and in SE2.
- **Intervals in single months.** The 90 % interval held only 80 % of the prices in February
  2026 and 85 % of the consumption in March 2026.
- **The naive forecast for prices** is the stronger of two candidates. The same hour one week
  earlier has a mean error of 42.1 EUR/MWh, against 31.6 for the last known day.
- **Not a clean test for the autumn.** The choice to predict changes from a recent level was
  made after looking at October to December 2026, which are inside this year. The inputs
  were chosen on 2025 only (see below). The live record on the page has no such problem.

The numbers are in `results/backtest.json`, with one row per month as well.

## Choosing the inputs

The inputs were chosen on three windows in 2025, all before the backtest year, so the choice
does not flatter the backtest. In each window the model was refitted every four weeks and
forecast the next four, one day at a time. The numbers are mean absolute errors.

| Price model (EUR/MWh) | 20 Jan to 11 May | 12 May to 31 Aug | 1 Sep to 21 Dec |
| --- | ---: | ---: | ---: |
| Lagged prices, consumption, calendar and weather | 16.9 | 11.6 | 16.4 |
| **Plus the weather as a change from the issue day (in use)** | **16.0** | **10.8** | **15.9** |
| Plus the grid operator's load forecast | not run | 11.6 | 16.5 |
| Plus the load forecast, neighbours' prices and yesterday's output | not run | 10.7 | 15.9 |

| Consumption model (MWh/h) | 20 Jan to 11 May | 12 May to 31 Aug | 1 Sep to 21 Dec |
| --- | ---: | ---: | ---: |
| Lagged consumption, calendar and weather | 215 | 148 | 196 |
| **Plus the grid operator's load forecast (in use)** | **179** | **139** | **199** |
| The grid operator's load forecast alone | 182 | 141 | 214 |

- **What ENTSO-E adds for prices is the data, not new inputs.** Mean prices in nine
  neighbouring zones, yesterday's nuclear, wind and hydro output and the load forecast were
  each added to the price model on the autumn window. None lowered the error (16.6 with the
  neighbours' prices and 16.9 with the output, both on top of the load forecast).
- **The weather forecast has to stay.** Without it, and with every other input in, the
  autumn error rose from 15.9 to 20.3 for prices and from 199 to 208 for consumption.
- **The load forecast is not a sure gain.** It lowered the consumption error by 17 % and 6 %
  in two windows and raised it by 2 % in the third.

These were one-off runs. The inputs that were left out are not fetched by the code.

## Code map

| Part | Where |
| --- | --- |
| ENTSO-E client and the series fetched from it | `elforecast/ingest/entsoe.py`, `elforecast/ingest/market.py` |
| Weather forecasts | `elforecast/ingest/weather.py` |
| SQLite store: observations, forecasts, scores, models, events | `elforecast/store.py` |
| Features with the point-in-time limits | `elforecast/features.py` |
| Quantile models and interval calibration | `elforecast/model.py` |
| Scoring and drift checks | `elforecast/monitor.py` |
| Daily job, training, champion and challenger | `elforecast/job.py` |
| The published state | `elforecast/publish.py` |
| Walk-forward backtest | `elforecast/backtest.py` |
| API and web page | `elforecast/app.py`, `elforecast/static/` |
| Cloud Storage and Blob Storage adapters, the only cloud imports | `elforecast/cloud/` |
| The same run on Delta tables, with the data steps in PySpark | `elforecast/lake/` |
| Terraform for Google Cloud | `infra/gcp/` |
| Terraform for Azure | `infra/` |
| The Databricks job | `databricks.yml` |

## Run it locally

Requires [uv](https://docs.astral.sh/uv/), Python 3.12 and a free token for the ENTSO-E
Transparency Platform. Register at `transparency.entsoe.eu`, ask for API access by email to
`transparency@entsoe.eu` and create the token under My Account. Put it in a file named `.env`
in this folder, which git ignores:

```
ENTSO=your-token
```

```bash
uv sync
uv run pytest -q -m "not spark"                   # no network or token needed, under a minute
uv run pytest -q                                  # with the lake tests, about five minutes
uv run python -m elforecast.job                   # fetch, score, train, forecast
uv run uvicorn elforecast.app:create_app --factory --port 8080
uv run python -m elforecast.backtest --weeks 52   # about 20 minutes on six cores
```

The first run of the job loads the history from March 2024, which takes some minutes. Run the job before 12:00 Swedish time if the forecast should count. All
settings are in `elforecast/config.py`.

## Deploy to Google Cloud

The service ran here from 30 December 2026 to 1 January 2027. Everything is still in place,
with the daily schedule paused (`schedule_paused` in `infra/gcp/variables.tf`), so that the two
clouds do not each keep their own record. `infra/gcp/` defines everything in Terraform: a Cloud Run job
that Cloud Scheduler starts every morning at 10:15 Swedish time, a Cloud Run service for the
web page that scales to zero, a Cloud Storage bucket for the database, the models and
`state.json`, and an image repository.

- **No keys for Google Cloud.** The job, the web service and the scheduler each run as their
  own service account. The job may read and write the state bucket. The web service may read
  `state.json` and nothing else in it. The scheduler may only start the job. GitHub Actions
  deploys through workload identity federation that trusts only the main branch of this
  repository, and the deployer's rights end at this project's image repository, service and job.
- **One secret.** The ENTSO-E token is in Secret Manager and only the job can read it.
  Terraform creates the secret empty and the value is added by hand, so the token never enters
  the Terraform state.
- **Safe overlap.** The job uploads the database only if it is still the version that was
  downloaded, so two overlapping runs cannot silently overwrite each other. This was checked
  against the real bucket: the run that lost the race was refused.
- **A way back.** The bucket keeps replaced versions of the database for two weeks.

```bash
cd infra/gcp
cp terraform.tfvars.example terraform.tfvars     # fill in the two values
terraform init
terraform apply -target=google_secret_manager_secret.entsoe_token
printf '%s' "$ENTSO" | gcloud secrets versions add elforecast-entsoe-token --data-file=-
terraform apply
cd ../..
scripts/deploy-gcp.sh your-project-id            # build, push and roll out the image
```

The job needs the token to exist before it can be created, hence the two steps. To let every
push to `main` roll out by itself, copy `GCP_PROJECT`, `GCP_WORKLOAD_IDENTITY_PROVIDER` and
`GCP_SERVICE_ACCOUNT` from `terraform output` into the repository variables. That rollout
from GitHub has not been run yet. The first deployment was made with the script.

To use the bucket from a local run, set `STORAGE=gcs`, `GCS_BUCKET` and `GOOGLE_CLOUD_PROJECT`
and log in with `gcloud auth application-default login`.

## Deploy to Azure

This is where the live page runs. `infra/` defines everything in Terraform: a Container App
for the web service that scales to zero, a Container Apps job that runs the daily routine on
the SQLite file, a Blob Storage container for the database, the models and `state.json`, and
Log Analytics. It runs in an Azure for Students subscription. The Container Apps job ran the
service on its first day here. It is started by hand only since the Databricks job took over
that evening (`job_scheduled` in `infra/variables.tf`), and the web service reads the
`state.json` that the Databricks job publishes.

- **No keys for Azure.** The job and the web service each have their own managed identity.
  The job may write to the state container, the web service may only read it. GitHub Actions
  deploys through a federated identity that trusts only the main branch of this repository.
- **One secret.** The ENTSO-E token is a secret of the daily job. The web service never gets
  it, since it fetches nothing. Terraform reads it from `terraform.tfvars` and keeps it in its
  state, and git ignores both.
- **Safe overlap.** The job uploads the database only if nobody changed it since the
  download, so two overlapping runs cannot silently overwrite each other. On Azure the upload
  has only been run without a competing run. A lost race has not been provoked there.
- **A standard environment, asked for by name.** Created without a mode, the Container Apps
  environment came out as Express in this subscription, and Express cannot run jobs. The
  `azurerm` provider has no argument for the mode, so the environment alone is defined through
  the `azapi` provider.
- **Region.** Azure for Students allows only a few regions and the list changes. The default
  here is Norway East. `az policy assignment list` shows the current list.

```bash
cd infra
cp terraform.tfvars.example terraform.tfvars     # fill in the four values
terraform init
terraform apply
```

The image has to exist before the first `apply`: push to `main` once, which builds it and
publishes it to GitHub's container registry, and make the package public. Then copy the four
`AZURE_` values from `terraform output` into the repository variables. From then on every push
to `main` is tested and rolled out to the web service and the Container Apps job. The first
two rollouts failed at the login: GitHub names this repository with its ids in the token
(`repo:owner@id/name@id:...`) and the federated identity expected `repo:owner/name:...`.
`github_repo` now holds the name as GitHub presents it, and the rollout of 1 January 2027
went through.

The move on 1 January 2027: the database, the models and `state.json` were copied from the
Cloud Storage bucket after that day's run on Google Cloud, and the schedule there was paused.
The job was then started once by hand on Azure. It ran after 12:00, so it fetched and scored
but added no forecast, and the forecasts already stored were left as they were.

To use the container from a local run, set `STORAGE=azure` and `AZURE_STORAGE_ACCOUNT_URL`,
log in with `az login`, and give your own user the Storage Blob Data Contributor role on the
container.

## The same run on Delta tables

`elforecast/lake/` holds the daily run once more, for a lakehouse: the data steps are written
in PySpark and the tables are Delta tables. It runs as a Databricks job on Azure, and since
the evening of 1 January 2027 it is the live service: it keeps the public record and
publishes the `state.json` that the web page reads.

```
ENTSO-E ─────┐
             ├──> bronze ──> silver ──> gold ──> champion, challenger ──> record ──> state.json
Open-Meteo ──┘
```

| Tables | What they hold | How they are written |
| --- | --- | --- |
| bronze | Every value as it was fetched, with the time of the fetch | Rows are only added. Delta refuses a change or a delete |
| silver | The newest fetched value per series, zone and hour, which is what the SQLite file holds | MERGE from the bronze rows that are new |
| gold | One row per zone and hour with the inputs of a model, one table per target | Replaced on every run |
| record | The models, their forecasts, the scores and the events | A forecast or a score is inserted only if it is not there yet |

The job has four tasks, one per arrow up to the models: fetch into bronze, bring silver up to
date, build gold, and then the daily routine itself. That last task is `job.run`, the same
function the SQLite service runs, given a store that reads and writes the Delta tables and the
gold tables as its feature frames. The models, the scoring, the drift checks and the published
state are the same code.

- **The features are the same.** `lake/features.py` builds in PySpark what `features.py`
  builds in pandas, with the same limits on what was known. A test builds both from the same
  made-up data, with missing hours and both clock changes in it, and requires every value to
  agree to nine digits. The `check` step does the same comparison on the real tables. On
  Databricks on 1 January 2027, all 96,664 rows per target agreed, with a largest difference
  of 2e-14 relative to the value.
- **The record is the same.** A test replays three mornings on a lake and compares the
  forecasts and the scores with the SQLite run of the same mornings.
- **Revisions are kept.** Each daily update fetches the last ten days again. The SQLite file
  keeps only the newest value of an hour. Bronze keeps every fetch, so what was known at an
  earlier moment can be read back (`silver.latest` with `as_of`). The models still read the
  newest values, as before.
- **The data does not need Spark.** It is about 450,000 rows. On a laptop pandas builds both
  feature frames in 2 seconds and the local Spark session takes 15. The point of this version
  is the platform, not the speed.
- **A move, not a second record.** `lake/migrate.py` carries a SQLite file over: the fetched
  values into bronze if it is empty, and the models, forecasts, scores and events into the
  record, replacing what the lake held. That is how the public record continued on the day
  the lake took over.

```bash
uv run python -m elforecast.lake migrate --local data/lake   # carry over data/elforecast.sqlite
uv run python -m elforecast.lake all --local data/lake       # fetch, refine, build, forecast
uv run python -m elforecast.lake check --local data/lake     # compare gold with pandas
```

The local session needs Java 17 or 21 and downloads the Delta Lake jars on its first start.

### On Azure Databricks

`infra/databricks.tf` defines a serverless workspace, a storage account for the tables and an
access connector, the managed identity Databricks reaches the storage as. `infra/lake.tf`
defines the catalog with its four schemas, a volume for the model files, a volume on the
container that `state.json` is published to, and a secret scope with the ENTSO-E token.
`databricks.yml` defines the job: four tasks on serverless compute, set to start at 10:15
Swedish time all year, and a second job that runs the check.

- **Nothing runs between the jobs.** A serverless workspace has no virtual machines, network
  or NAT gateway in the subscription. Azure created no second resource group for it. What a
  run costs has not been measured.
- **No keys.** Databricks reads and writes the storage account as the access connector's
  identity. Terraform and the Databricks CLI sign in through `az login`, so no token for
  Databricks is stored. The ENTSO-E token is in a secret scope, and in the Terraform state.
- **The web service gets one container.** `state.json` is published to a container of its
  own, and the web service's identity may read that container and nothing else in the lake.
- **The first runs.** On 1 January 2027 a first run loaded the whole history from ENTSO-E
  and Open-Meteo into an empty lake, trained two models and forecast, in 9 minutes. A second
  run took 4 minutes: it fetched the last days again, updated 3,352 hours in silver and added
  no forecast, since the day's forecasts were already stored.
- **The takeover.** The same evening the Container Apps job was taken off its schedule, and
  its database and model files were copied to a volume and carried over by the migration
  job: 4 models, 1,344 forecasts, 16 scores and 4 events. The run that followed added no
  forecast and no score. The state it published had the same record, models, events and
  forecasts as the state on the page. What differed was the time, the share in the inputs
  check (0.157 against 0.156 for prices) and 71 of 1,056 shown price outcomes, by 0.01
  EUR/MWh, where a mean ending in half a cent was rounded the other way. Then the web service
  was pointed at the new container and the schedule was switched on.
- **One job at a time.** The job allows one run at a time, so two runs cannot write the same
  tables. The migration job replaces the record with whatever SQLite file lies in the
  volume's `incoming` folder. That folder was emptied after the move, so a start by mistake
  fails and changes nothing.
- **What has not been seen.** The job has not yet run at its scheduled time, and no forecast
  of its own has been issued before 12:00. What a run costs has not been measured. The
  rollout from GitHub does not deploy the bundle: after a change to the code the wheel is
  deployed with `databricks bundle deploy`.
- **The way back.** The SQLite file of 1 January 2027 is still in the first container. To go
  back, pause this job (`schedule` in `databricks.yml`), set `job_scheduled` and give the web
  service `storage_env` again in `infra/apps.tf`. Forecasts made since would stay in the lake.

```bash
cd infra
terraform apply -target=azapi_resource.databricks      # the workspace first
terraform apply                                        # then what is defined inside it
cd ..
export DATABRICKS_HOST=$(terraform -chdir=infra output -raw databricks_url)
databricks bundle deploy                               # build the wheel and create the jobs
databricks bundle run daily
databricks bundle run check
```

The provider for Databricks can only sign in once the workspace exists, hence the two steps.
Azure refuses a workspace without a pricing tier, also a serverless one, so the tier is set.

## Data and licences

| Data | Source | Terms |
| --- | --- | --- |
| Day-ahead prices | ENTSO-E Transparency Platform | Free with a token. Reuse not settled, see Limits |
| Consumption (total load) and the load forecast | ENTSO-E Transparency Platform, supplied by Svenska kraftnät | Free with a token. Grid operators' data is under an open data licence since 2019 |
| Weather forecasts | Open-Meteo | CC BY 4.0, free for non-commercial use |

## Limits

- The price model knows nothing about reservoir levels, fuel prices or outages. Lagged prices
  carry some of that, but a sudden change shows up a day late. Neighbouring countries' prices
  and yesterday's nuclear output were tried as inputs and did not help.
- Training data starts in April 2024, when the archive of old weather forecasts becomes
  complete. That is less than three years.
- "Consumption" is ENTSO-E's total load, which the grid operator works out from production
  and flows between zones. It has the same mean as metered consumption but is much noisier
  in SE1 and SE2, where the flows are large next to the consumption, and it has a few
  plainly faulty hours (75 in SE1 and 188 in SE2 since April 2023, none in SE3). Nothing is
  filtered out.
- Whether the load forecast is really out by 10:00 every day has not been observed, only
  that the rule says so and that it was out at 14:40 on one day. The job runs at 10:15
  Swedish time. If the forecast is late, the consumption forecast is issued without it and the
  page shows an alert.
- The stored load forecast is what ENTSO-E holds today. If the grid operator revised a
  forecast after the bids closed, the backtest has used the revised one.
- ENTSO-E may correct the load after it is first published. The scores use the figures that
  were stored when a day was scored.
- It is not settled whether day-ahead prices may be republished freely. ENTSO-E opened the
  grid operators' data for reuse in 2019 without naming which series that covers.
