"""Launch the read-only earthquake explorer with python dashboard/app.py."""

import sys
from math import floor
from pathlib import Path

import dash_ag_grid as dag
from dash import Dash, Input, Output, State, dcc, html

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dashboard import figures
from dashboard.data_access import COUNTRIES, DATABASE, WarehouseError, filter_events, metrics, read_snapshot


def option(label, value):
    return {"label": label, "value": value}


def control(label, name, options, value):
    return html.Div([html.Label(label, htmlFor=name),
                     dcc.Dropdown(id=name, options=options, value=value, clearable=False, searchable=False)])


def graph_card(title, note, name):
    return html.Section([html.H2(title), html.P(note, className="caption"),
                         html.Div(dcc.Graph(id=name, responsive=True, config={"displaylogo": False, "scrollZoom": False,
                                  "modeBarButtonsToRemove": ["select2d", "lasso2d"]}), className="plot-frame")],
                        className=f"panel chart {name}")


def event_grid():
    fields = [
        ("UTC event time", "event_time", 205), ("Magnitude", "magnitude", 108), ("Depth (km)", "depth_km", 111),
        ("Nearest populated place", "place_name", 200), ("Nearest-place country", "country", 175),
        ("Distance (km)", "distance_km", 130), ("USGS event ID", "event_id", 150),
    ]
    columns = []
    for label, field, width in fields:
        column = {"headerName": label, "field": field, "minWidth": width}
        if field in ("magnitude", "depth_km", "distance_km"):
            precision = ".1f" if field == "magnitude" else ".2f"
            column.update(type="numericColumn", valueFormatter={
                "function": f"params.value == null ? '—' : d3.format('{precision}')(params.value)"})
        columns.append(column)
    return dag.AgGrid(id="events", columnDefs=columns, rowData=[], className="ag-theme-quartz",
                      defaultColDef={"sortable": True, "resizable": True, "editable": False, "flex": 1},
                      dashGridOptions={"pagination": True, "paginationPageSize": 10, "paginationPageSizeSelector": False,
                                       "rowHeight": 35, "headerHeight": 42, "animateRows": False,
                                       "localeText": {"noRowsToShow": "No matching events"}},
                      style={"width": "100%", "height": 454})


def layout():
    return html.Div([
        html.Header(html.Div([html.Span("DSC 620   /   Data Engineering", className="course"),
                              html.Nav([html.A("Analysis", href="#analysis"), html.A("Event records", href="#records"),
                                        html.A("Methodology", href="#method")])], className="mast-inner")),
        html.Main([
            html.Section([html.H1("Eastern Mediterranean Earthquake Explorer"),
                          html.P("USGS earthquake activity and the nearest GeoNames populated places in Lebanon, Turkey and Cyprus.",
                                 className="subtitle"), html.P(id="coverage", className="coverage", role="status")]),
            html.Section([
                control("Year (UTC)", "year", [option("All years", "all")], "all"),
                control("Minimum magnitude", "minimum", [option("4.0 and above", 4)], 4),
                control("Country of nearest populated place", "country",
                        [option("All countries", "all"), *[option(v, k) for k, v in COUNTRIES.items()]], "all"),
                html.Button("Reset filters", id="reset", n_clicks=0),
            ], className="panel filters", id="analysis"),
            html.Div([html.Div([html.Div(name, className="metric-label"), html.Strong("—", id=key)],
                               className="metric") for key, name in (
                ("total", "Total earthquakes"), ("maximum", "Maximum magnitude"),
                ("average", "Average magnitude"), ("matched", "Matched earthquakes"))], className="metrics"),
            html.Div([
                graph_card("Monthly earthquake frequency", "UTC event dates · includes zero-count months", "frequency"),
                graph_card("Earthquake epicenters", "Epicenter coordinates · color and size indicate magnitude", "map"),
                graph_card("Magnitude distribution", "Event counts in half-magnitude intervals", "magnitudes"),
            ], className="charts"),
            html.Section([html.Div([html.Div([html.H2("Earthquake records"),
                                  html.P("Newest first. Select a column heading to sort.", className="caption")]),
                                  html.Div([html.Label("Search event records", htmlFor="search", className="sr-only"),
                                            dcc.Input(id="search", type="search", placeholder="Search event records",
                                                      debounce=False, className="search")])], className="table-heading"),
                          event_grid()], id="records", className="panel records"),
            html.Section([html.H2("Methodology and limitations"), html.Div([
                html.Div([html.H3("Study area"), html.P("USGS events of magnitude 4.0 or greater were selected within "
                         "32–43° N and 27–43° E. The 2026 study period ends on December 1. Compare partial years with care.")]),
                html.Div([html.H3("Nearest place"), html.P("Each epicenter is matched by great-circle distance to the closest "
                         "eligible GeoNames populated place in Lebanon, Turkey or Cyprus. A settlement elsewhere may be closer. "
                         "The country filter describes the matched place. An epicenter can lie across a border or offshore.")]),
                html.Div([html.H3("Interpretation"), html.P("A reported population of zero can occur in inhabited places. "
                         "Proximity alone does not establish damage, exposure or seismic risk. The stored USGS and GeoNames "
                         "snapshot may differ from later source revisions.")]),
            ], className="notes"), html.P([
                "Populated places from ", html.A("GeoNames", href="https://www.geonames.org/export/"),
                " (", html.A("CC BY 4.0", href="https://creativecommons.org/licenses/by/4.0/"),
                "). Map boundaries from Natural Earth (1:50m, public domain)."
            ], className="caption")],
                         id="method", className="method")
        ])
    ])


def dashboard_values(path, year, minimum, country):
    # Dash can clear a selection when a replacement snapshot changes the options.
    year, minimum, country = year or "all", 4 if minimum is None else minimum, country or "all"
    try:
        snapshot = read_snapshot(path)
    except WarehouseError as exc:
        return (str(exc), [option("All years", "all")], [option("4.0 and above", 4)],
                "—", "—", "—", "—", figures.figure(), figures.figure(), figures.figure(), [])
    years = range(snapshot.start.year, snapshot.end.year + 1) if snapshot.start else []
    year_options = [option("All years", "all"), *[option(str(y), y) for y in years]]
    max_mag = max((r["magnitude"] for r in snapshot.events), default=4)
    thresholds = [option(f"{i / 2:.1f} and above", i / 2) for i in range(8, floor(2 * max_mag) + 1)]
    rows = filter_events(snapshot.events, year, minimum, country)
    total, maximum, average, matched = metrics(rows)
    coverage = "No events in the committed warehouse."
    if snapshot.start:
        name = "Study period" if snapshot.known_period else "First to last stored event"
        coverage = f"{name}  ·  {snapshot.start:%d %b %Y} – {snapshot.end:%d %b %Y} UTC"
        if snapshot.known_period:
            coverage += "  ·  Partial 2026 coverage through December 1"
    table = [{"event_id": r["event_id"], "event_time": r["event_time_utc"].replace("T", " ").removesuffix("Z"),
              "magnitude": r["magnitude"], "depth_km": r["depth_km"], "distance_km": r["distance_km"],
              "place_name": r["place_name"], "country": COUNTRIES.get(r["country_code"], "—")} for r in rows]
    return (coverage, year_options, thresholds, f"{total:,}", "—" if maximum is None else f"{maximum:.1f}",
            "—" if average is None else f"{average:.2f}", f"{matched:,}", figures.frequency(rows, snapshot, year),
            figures.epicenters(rows), figures.magnitudes(rows), table)


def create_app(path=DATABASE):
    app = Dash(__name__, title="Eastern Mediterranean Earthquake Explorer",
               assets_folder=str(Path(__file__).with_name("assets")), serve_locally=True)
    app.layout = layout()
    outputs = [Output("coverage", "children"), Output("year", "options"), Output("minimum", "options"),
               *[Output(k, "children") for k in ("total", "maximum", "average", "matched")],
               *[Output(k, "figure") for k in ("frequency", "map", "magnitudes")], Output("events", "rowData")]

    @app.callback(outputs, Input("year", "value"), Input("minimum", "value"), Input("country", "value"))
    def update(year, minimum, country):
        return dashboard_values(path, year, minimum, country)

    @app.callback(Output("year", "value"), Output("minimum", "value"), Output("country", "value"),
                  Output("search", "value"), Input("reset", "n_clicks"), prevent_initial_call=True)
    def reset(_):
        return "all", 4, "all", ""

    app.clientside_callback(
        "function(text, options) {return {...options, quickFilterText: text || ''};}",
        Output("events", "dashGridOptions"), Input("search", "value"), State("events", "dashGridOptions"))
    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=8050, debug=False)
