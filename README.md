# Passenger rights in Danish public transport

DTU 02268 Process-Oriented and Event-Driven Software Systems, Group 14.

Six processes that handle what a passenger is entitled to when a journey does not go as planned, on Movia buses and local trains, DSB trains and S-tog, and the Rejsekort ticket system.

| | Process | Owner | Notation | Executed |
|---|---|---|---|---|
| P1 | Travel guarantee claim (Movia) | Liam Palmqvist | BPMN + DMN | Camunda 7, Siddhi |
| P2 | Ticket inspection and fine (Movia) | Francesco Fantin | BPMN + DMN | no |
| P3 | Fine dispute | Petru-Razvan Ilisei | DCR | dcrgraphs.net, Siddhi |
| P4 | Missed check-out (Basiskort) | Riccardo Samori | DCR | no |
| P5 | Assistance for passengers with reduced mobility (DSB) | Viktoras Staponas | BPMN | no |
| P6 | Commuter compensation (DSB S-tog) | Umuro Elema Isako | BPMN + DMN | no |

## Folders

- `identification/`: process landscape and portfolio
- `processes/p1` to `processes/p6`: the models of each process, plus the code of P1 and P3
- `processes/process-rules.txt`: link to the rules of all processes, each with its source
- `report/`: link to the report

How to run P1 and P3: `processes/p1/README.md` and `processes/p3/README.md`.
