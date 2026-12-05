```mermaid
flowchart LR
  A[Acquire: SQLite readings] --> B[Validate]
  B -->|valid| C[Clean: trim + duplicate sets]
  B -->|invalid| X[Error log]
  C --> D[Process: kWh + bill estimate]
  D --> E[(SQLite)]
  E --> F[/REST API /api/readings/]
  F --> G[Dashboard chart]
```
