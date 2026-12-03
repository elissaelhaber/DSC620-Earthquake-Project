"""Plot the filtered event rows without fetching tiles or geographic topology."""

import json
from collections import Counter
from datetime import date
from functools import cache
from math import floor
from pathlib import Path

import plotly.graph_objects as go

from .data_access import COUNTRIES

INK, TEAL, GRID = "#18354a", "#087d78", "#e1e9ea"


def figure():
    fig = go.Figure()
    fig.update_layout(template="plotly_white", font=dict(family="Arial, sans-serif", color=INK, size=12),
                      margin=dict(l=53, r=16, t=14, b=45), showlegend=False,
                      hoverlabel=dict(bgcolor="white", font_size=13), paper_bgcolor="white")
    fig.update_xaxes(showgrid=False, automargin=True)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, automargin=True)
    return fig


def empty_note(fig):
    fig.add_annotation(x=.5, y=.52, xref="paper", yref="paper", showarrow=False,
                       text="No earthquakes match these filters", bgcolor="white", borderpad=8)


def monthly_counts(rows, start, end, year):
    """Calendar months follow the observation window, even when filters remove all events."""
    months, counts = [], Counter(r["full_date"][:7] for r in rows)
    if start and end:
        first = max(start, date(year, 1, 1)) if year != "all" else start
        last = min(end, date(year, 12, 31)) if year != "all" else end
        month = first.replace(day=1)
        while month <= last and first <= last:
            months.append(month.isoformat()[:7])
            month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    return months, [counts[m] for m in months]


def frequency(rows, snapshot, year):
    fig = figure()
    months, counts = monthly_counts(rows, snapshot.start, snapshot.end, year)
    fig.add_bar(x=[m + "-01" for m in months], y=counts, marker_color=TEAL,
                hovertemplate="%{x|%B %Y}<br>%{y:,d} earthquakes<extra></extra>")
    fig.update_layout(bargap=.18)
    fig.update_xaxes(type="date", tickformat="%b\n%Y" if len(months) < 18 else "%Y",
                     dtick="M2" if len(months) < 18 else "M12")
    fig.update_yaxes(title_text="Earthquakes", rangemode="tozero")
    if rows:
        peak = counts.index(max(counts))
        month = date.fromisoformat(months[peak] + "-01")
        fig.add_annotation(x=month.isoformat(), y=counts[peak], text=f"{month:%b %Y} · {counts[peak]:,}",
                           showarrow=False, xanchor="left" if peak < len(months) / 2 else "right",
                           xshift=7 if peak < len(months) / 2 else -7, yanchor="top",
                           bgcolor="white", font=dict(size=12, color=INK))
    else:
        empty_note(fig)
    return fig


def magnitudes(rows):
    fig = figure()
    # Left-closed half-magnitude bins. Keep the raw measurements for the other views.
    bins = Counter(floor(r["magnitude"] * 2) for r in rows)
    starts = [i / 2 for i in range(8, max(bins, default=8) + 1)]
    fig.add_bar(x=[x + .25 for x in starts], y=[bins[int(x * 2)] for x in starts],
                customdata=[f"{x:.1f} ≤ M < {x + .5:.1f}" for x in starts], width=.43,
                marker_color="#368985", hovertemplate="%{customdata}<br>%{y:,d} earthquakes<extra></extra>")
    fig.update_xaxes(title_text="Magnitude", tick0=4, dtick=.5, tickformat=".1f",
                     range=[3.96, starts[-1] + .54])
    fig.update_yaxes(title_text="Earthquakes", rangemode="tozero")
    if not rows:
        empty_note(fig)
    return fig


@cache
def land_coordinates():
    """Only the packaged, immutable basemap is cached."""
    resource = Path(__file__).with_name("geography.json")
    countries = json.loads(resource.read_text(encoding="utf-8"))["countries"]
    xs, ys = [], []
    for rings in countries.values():
        for ring in rings:
            for lon, lat in ring:
                xs.append(lon)
                ys.append(lat)
            xs.append(None)
            ys.append(None)
    return xs, ys


def epicenters(rows):
    fig = figure()
    xs, ys = land_coordinates()
    fig.add_scatter(x=xs, y=ys, mode="lines", fill="toself", fillcolor="#f2f1e9",
                    line=dict(color="#a6b7b2", width=.8), hoverinfo="skip", name="Land")
    labels = [(32.7, 39.9, "TURKEY"), (33.3, 35.1, "CYPRUS"), (35.8, 33.8, "LEBANON"),
              (38.8, 34.9, "SYRIA"), (29.3, 33.1, "Mediterranean Sea"), (41.1, 42.1, "Black Sea")]
    fig.add_scatter(x=[v[0] for v in labels], y=[v[1] for v in labels], text=[v[2] for v in labels],
                    mode="text", textfont=dict(size=11, color="#566e71"), hoverinfo="skip", name="Geography")
    details = [[r["event_time_utc"], r["magnitude"], "Unavailable" if r["depth_km"] is None else f'{r["depth_km"]:g} km',
                r["place_name"], COUNTRIES.get(r["country_code"], "Unknown"), r["distance_km"]] for r in rows]
    fig.add_scatter(x=[r["longitude"] for r in rows], y=[r["latitude"] for r in rows], customdata=details,
                    mode="markers", name="Epicenters",
                    marker=dict(size=[5 + 2 * (r["magnitude"] - 4) for r in rows], opacity=.82,
                                color=[r["magnitude"] for r in rows], cmin=4, cmax=max([8, *(r["magnitude"] for r in rows)]),
                                colorscale=[[0, "#39817e"], [.4, "#164759"], [.7, "#c37b35"], [1, "#a43d28"]],
                                showscale=bool(rows), line=dict(width=.35, color="white"),
                                colorbar=dict(title=dict(text="Magnitude", side="right"), thickness=9, len=.72)),
                    hovertemplate="%{customdata[0]} UTC<br>M %{customdata[1]:.1f} · Depth %{customdata[2]}"
                                  "<br>Epicenter %{y:.3f}° N, %{x:.3f}° E<br>Nearest %{customdata[3]}, %{customdata[4]}"
                                  "<br>Distance %{customdata[5]:.2f} km<extra></extra>")
    fig.update_layout(plot_bgcolor="#dceced", margin=dict(l=35, r=8, t=8, b=28), dragmode="zoom")
    fig.update_xaxes(range=[26, 44], ticksuffix="°E", dtick=4, constrain="domain", zeroline=False)
    fig.update_yaxes(range=[31, 44], ticksuffix="°N", dtick=3, showgrid=False,
                     scaleanchor="x", scaleratio=1.26, constrain="domain")
    if not rows:
        empty_note(fig)
    return fig
