# Process 6 Replay & Benchmark Runner

Data generation is decoupled from execution:

1. **Generate persistent SQLite dataset once** (`processes/p6/data/dsb_p6.db`):
   ```bash
   python3 processes/p6/data/generate_dataset.py
   ```
2. **Replay stored data against AS-IS, TO-BE, or both (`compare`)**:
   ```bash
   # Compare AS-IS vs TO-BE across all 3 corridors
   python3 processes/p6/event_streams/run_benchmark.py --mode compare

   # Run a single corridor for fast iteration
   python3 processes/p6/event_streams/run_benchmark.py --mode compare --routes "Svanemøllen – Farum"

   # Run TO-BE only
   python3 processes/p6/event_streams/run_benchmark.py --mode to-be
   ```
