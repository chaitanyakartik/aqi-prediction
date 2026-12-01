"""AQI dashboard (Streamlit). Reads only the gold layer plus pipeline bookkeeping tables."""
import os

import pandas as pd
import plotly.express as px
import psycopg2
import streamlit as st

st.set_page_config(page_title="AQI Dashboard", layout="wide")

CATEGORY_ORDER = ["Good", "Satisfactory", "Moderate", "Poor", "Very Poor", "Severe"]
# CPCB's own colour scale for the six categories
CATEGORY_COLORS = {"Good": "#009933", "Satisfactory": "#58FF09", "Moderate": "#FFFF00",
                   "Poor": "#FFA500", "Very Poor": "#FF0000", "Severe": "#990000"}


@st.cache_data(ttl=300)
def q(sql: str) -> pd.DataFrame:
    conn = psycopg2.connect(host=os.getenv("POSTGRES_HOST", "localhost"), port=os.getenv("POSTGRES_PORT", "5432"),
                            dbname=os.getenv("POSTGRES_DB"), user=os.getenv("POSTGRES_USER"),
                            password=os.getenv("POSTGRES_PASSWORD"))
    try:
        return pd.read_sql(sql, conn)
    finally:
        conn.close()


st.title("Air Quality Index: Indian cities")
try:
    daily = q("SELECT * FROM gold.station_daily WHERE aqi IS NOT NULL ORDER BY date_local")
except Exception as exc:  # tables not created yet
    st.error(f"Warehouse not ready: {exc}. Run the aqi_daily DAG first.")
    st.stop()
if daily.empty:
    st.warning("No AQI rows yet. Trigger the aqi_daily DAG in Airflow, then refresh.")
    st.stop()
daily["date_local"] = pd.to_datetime(daily["date_local"])

# ---- filters
cities = sorted(daily.city.unique())
c1, c2 = st.columns([2, 3])
pick = c1.multiselect("Cities", cities, default=cities)
lo, hi = daily.date_local.min().date(), daily.date_local.max().date()
dates = c2.slider("Date range", min_value=lo, max_value=hi, value=(lo, hi))
d = daily[daily.city.isin(pick) & daily.date_local.between(pd.Timestamp(dates[0]), pd.Timestamp(dates[1]))]

# ---- 1. Latest AQI per city (KPI tiles)
st.subheader("1 · Latest AQI by city")
city = q("SELECT * FROM gold.city_daily ORDER BY date_local")
latest = city[city.city.isin(pick)].sort_values("date_local").groupby("city").tail(1)
cols = st.columns(max(len(latest), 1))
for col, (_, r) in zip(cols, latest.iterrows()):
    col.metric(r.city, f"{r.aqi_mean:.0f}")
    col.caption(f"{r.aqi_category} · {r.date_local}")

# ---- 2. AQI trend by date and station
st.subheader("2 · AQI trend by station")
fig = px.line(d, x="date_local", y="aqi", color="station_name", line_group="station_name", render_mode="svg",
              hover_data=["city", "aqi_category", "dominant_pollutant"], labels={"date_local": "", "aqi": "AQI"})
for upper in (50, 100, 200, 300, 400):
    fig.add_hline(y=upper, line_dash="dot", line_color="grey", opacity=0.4)
st.plotly_chart(fig, use_container_width=True)

# ---- 3. Pollutant contribution
st.subheader("3 · Which pollutant drives the AQI")
a, b = st.columns(2)
dom = d.assign(month=d.date_local.dt.to_period("M").astype(str)).groupby(["month", "dominant_pollutant"]).size()
dom = dom.rename("days").reset_index()
a.plotly_chart(px.bar(dom, x="month", y="days", color="dominant_pollutant", title="Dominant pollutant, days per month"),
               use_container_width=True)
si = d.melt(id_vars=["city"], value_vars=[c for c in d.columns if c.startswith("si_")], var_name="pollutant",
            value_name="sub_index").dropna()
si["pollutant"] = si["pollutant"].str.removeprefix("si_")
b.plotly_chart(px.box(si, x="pollutant", y="sub_index", color="city", title="Sub-index distribution per pollutant"),
               use_container_width=True)

# ---- 4. City comparison
st.subheader("4 · City comparison")
a, b = st.columns(2)
a.plotly_chart(px.box(d, x="city", y="aqi", color="city", title="Daily AQI by city (station-days)"),
               use_container_width=True)
share = d.groupby(["city", "aqi_category"]).size().rename("days").reset_index()
share["share"] = share.days / share.groupby("city").days.transform("sum")
b.plotly_chart(px.bar(share, x="city", y="share", color="aqi_category", title="Share of days per AQI category",
                      category_orders={"aqi_category": CATEGORY_ORDER}, color_discrete_map=CATEGORY_COLORS),
               use_container_width=True)

# ---- 5. Hourly and monthly patterns
st.subheader("5 · Hour-of-day × month pattern (PM2.5)")
city_list = ", ".join("'" + c.replace("'", "''") + "'" for c in pick)
hm = q(f"""SELECT month, hour_local, avg(pm25) AS pm25 FROM gold.station_hourly
           WHERE city IN ({city_list}) AND pm25 IS NOT NULL GROUP BY 1, 2""")
if not hm.empty:
    grid = hm.pivot(index="month", columns="hour_local", values="pm25")
    st.plotly_chart(px.imshow(grid, aspect="auto", color_continuous_scale="YlOrRd",
                              labels={"x": "hour of day (local)", "y": "month", "color": "PM2.5 µg/m³"}),
                    use_container_width=True)

# ---- 6. Weather impact
st.subheader("6 · Weather impact on AQI")
wvar = st.selectbox("Weather variable", ["humidity_pct", "wind_speed_kmh", "temperature_c", "precipitation_mm",
                                         "pressure_hpa"])
wd = d.dropna(subset=[wvar])
if len(wd) > 2:
    r = wd[[wvar, "aqi"]].corr(method="spearman").iloc[0, 1]
    st.caption(f"Spearman correlation between {wvar} and daily AQI: **{r:+.2f}** (n = {len(wd)} station-days)")
    st.plotly_chart(px.scatter(wd, x=wvar, y="aqi", color="city", opacity=0.5, render_mode="svg"), use_container_width=True)

# ---- 7. Pipeline health
st.subheader("7 · Pipeline health")
a, b, c = st.columns(3)
log = q("""SELECT run_id, source, status, count(*) AS requests, sum(row_count) AS rows
           FROM meta.ingest_log GROUP BY 1, 2, 3 ORDER BY max(extracted_at) DESC LIMIT 30""")
a.markdown("**Ingestion log** (latest runs)")
a.dataframe(log, hide_index=True)
rej = q("SELECT source, rule, count(*) AS rows FROM clean.rejected_records GROUP BY 1, 2 ORDER BY 3 DESC")
b.markdown("**Rejected records by rule**")
b.dataframe(rej, hide_index=True)
mp = q("""SELECT pollutant, count(*) AS days_below_16h FROM clean.missing_periods GROUP BY 1 ORDER BY 2 DESC""")
c.markdown("**Missing periods** (station-days with < 16 h)")
c.dataframe(mp, hide_index=True)
