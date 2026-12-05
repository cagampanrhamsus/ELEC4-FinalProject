import os
import requests


class WeatherServiceError(Exception):
    pass


def get_weather(city="Urdaneta"):
    try:
        geo = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1, "language": "en", "format": "json"},
            timeout=5,
        )
        geo.raise_for_status()
        result = geo.json().get("results")
        if not result:
            raise WeatherServiceError("Location not found")
        location = result[0]
        response = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": location["latitude"],
                "longitude": location["longitude"],
                "current": "temperature_2m,rain",
                "timezone": "Asia/Manila",
            },
            timeout=5,
        )
        response.raise_for_status()
        current = response.json().get("current", {})
        return {
            "city": location["name"],
            "temperature": current.get("temperature_2m"),
            "rain": current.get("rain", 0),
            "source": "Open-Meteo",
        }
    except requests.RequestException as exc:
        raise WeatherServiceError("Weather API is temporarily unavailable.") from exc
