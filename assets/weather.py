"""Fictional daily observations. All measurements are integers or missing."""
import json
import sys

observations = {
    'temperature': [15, 18, None, 14, 21, 17, 17],
    'rain': [0, 2, 5, None, 0, 1, 0],
    'wind': [3, 5, 4, 6, 8, 7, 2]
}
if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] in observations:
        print(json.dumps(observations[sys.argv[1]]))
    else:
        print('python3 weather.py temperature | rain | wind. Daily readings, oldest first. Null means missing.')
