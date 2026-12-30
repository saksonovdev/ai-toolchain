# Имена и привязки агентов

## ADDED Requirements

### Requirement: Имена участников такта

AutoDev MUST различать Timer, Scheduler, Reconciliation Loop и Worker
и показывать имена агентов с суффиксом Agent.

#### Scenario: Передача шага

- **WHEN** диспетчер выбирает запуск
- **THEN** диагностика различает такт, решение, передачу SchedulerAgent
  с маршрутом и результат агента
- **AND** действуют имена PlanAgent, ReleaseAgent, DevAgent и ReviewAgent,
  а SpecAgent зарезервирован до подключения

### Requirement: Совместимость сессий

Настройка MUST сохранять ID, историю, таймер, выдачу, доставку и операции.

#### Scenario: Повтор после прерывания

- **WHEN** при активной выдаче переименована лишь часть сессий
- **THEN** повтор сопоставляет Scheduler и MaintenanceScheduler с разными
  маршрутами SchedulerAgent, CodeReviewAgent с ReviewAgent и сохраняет
  исходную попытку без повторной выдачи

#### Scenario: Неоднозначная привязка

- **WHEN** прежнее и новое имя указывают на разные сессии одной роли
- **THEN** настройка сообщает причину до создания сессий или таймера
