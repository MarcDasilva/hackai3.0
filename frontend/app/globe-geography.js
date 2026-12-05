export const hubs = {
  Princeton: [-74.65, 40.35],
  London: [-0.12, 51.51],
  Zürich: [8.54, 47.38],
  Berkeley: [-122.27, 37.87],
  Toronto: [-79.38, 43.65],
  Nairobi: [36.82, -1.29],
  "São Paulo": [-46.63, -23.55],
  Tokyo: [139.69, 35.68],
  Singapore: [103.82, 1.35],
  Melbourne: [144.96, -37.81],
  "Cape Town": [18.42, -33.93],
};
export const routes = [
  ["Princeton", "London"],
  ["Princeton", "São Paulo"],
  ["Toronto", "Berkeley"],
  ["London", "Nairobi"],
  ["São Paulo", "Cape Town"],
  ["Zürich", "Singapore"],
  ["Tokyo", "Berkeley"],
  ["Singapore", "Melbourne"],
  ["Tokyo", "Singapore"],
].map((pair) => ({ type: "LineString", coordinates: pair.map((name) => hubs[name]) }));
