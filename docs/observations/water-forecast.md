# Water level forecast runs and their accuracy

NWPS publishes one forecast for Provincetown Harbor (PVHM3) at a time. Each new run replaces the last one. This service keeps every run and scores it at each high tide.

## Sources

| Data | Source | Notes |
| --- | --- | --- |
| New runs | [NWPS stageflow](https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow) | Checked every 10 minutes |
| Past and missed runs | [Iowa Environmental Mesonet HML archive](https://mesonet.agron.iastate.edu/request/hml.php) | June 14, 2017 onward. Public domain. Credit is requested |
| Observed level | [USGS MacMillan Pier gauge](https://waterdata.usgs.gov/monitoring-location/USGS-420259070105600/) | Converted with ft MLLW = ft NAVD88 + 5.462 under [policy section 6](../../policy/usgs-macmillan.md) |
| Tide table | [CO-OPS station 8446121](https://tidesandcurrents.noaa.gov/noaatidepredictions.html?id=8446121) | Predicted time and height of each high tide |

The NOAA observed feed does not score forecasts. It stayed at exactly 12.98 ft through three high tides in November and December 2026.

## How a run is scored

1. The observed high is the highest gauge reading within 2 hours of the predicted high tide. A gap of more than 33 minutes leaves the tide unscored.
2. The forecast high is the peak of the hourly values in the same period. A parabola through the top three hours finds a peak between hours.
3. The miss is the forecast high minus the observed high. A negative miss means that the forecast was too low.

The accuracy route groups forecasts by what they predicted. It does not group by the observed level. A group picked by outcome would make every forecast look too low.

## Provincetown-tuned forecast (beta)

Method `recent-miss-1` subtracts part of the recent miss from the NWPS forecast.

- The recent miss is the mean miss at the last four high tides that settled before the run came out. Each tide counts once, through the newest run issued in the 24 hours before it.
- The part removed is 0.6 up to 12 hours ahead, 0.4 at 36 hours and 0.3 from 60 hours. It changes evenly between these points.

The parts were fitted on runs from 2017 to 2023. The accuracy route starts on January 1, 2024, so those runs are a separate test. The first results are below.

| Hours ahead | NWPS mean miss | Tuned mean miss | Tide table mean miss |
| --- | --- | --- | --- |
| 1 to 24 | 0.38 ft | 0.29 ft | 0.79 ft |
| 24 to 48 | 0.40 ft | 0.34 ft | 0.78 ft |
| 48 to 72 | 0.40 ft | 0.36 ft | 0.78 ft |

Few tides in the test reached 13 ft, so the gain in large storms is not proven. The tuned level is Town guidance. It is not an official forecast. Always label it "Provincetown-tuned forecast (beta)" and show the NWPS forecast with it.

`tuned_live` is true when the recent miss was stored within 3 hours of the run. It is false when it was worked out later. A stored recent miss never changes.
