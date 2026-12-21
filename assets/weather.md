---
name: weather-observations
description: Calculate descriptive statistics from synthetic daily weather readings.
---

Use python3 weather.py followed by temperature, rain or wind as a separate command.
Day numbers start at 1. Ignore null values without changing the original day numbers. Zero is a valid measurement.
For temperature, divide by the count of valid days. Count rainfall only on days above zero.
For wind, treat the requested threshold as inclusive and reset the streak at every lower or missing reading.
Use the JSON field names in the request and return numbers without units.
