graph [
  directed 1
  node [
    id 0
    AS "0"
    region "north_america"
    bandwidth "238Mbit"
  ]
  node [
    id 1
    AS "1"
    region "europe"
    bandwidth "236Mbit"
  ]
  edge [
    source 0
    target 1
    latency "20ms"
    bandwidth "500Mbit"
  ]
  edge [
    source 0
    target 0
    latency "10ms"
    bandwidth "1Gbit"
  ]
]
