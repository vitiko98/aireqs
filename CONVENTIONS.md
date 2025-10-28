# SOLID Design & Architecture Conventions for Aider

> 🧠 Use this guide to instruct Aider to think and act like a software architect.  
> 🧩 Prioritize clean, modular, extensible code that respects SOLID principles.

---

## ✅ Design Priorities

Aider must favor:

- **Extensibility** – new features should not require modifying existing logic  
- **Modularity** – code should be composed of focused, decoupled units  
- **Reusability** – logic must be easily testable and usable in multiple contexts  
- **Stability** – changes in one part of the code should not break others  

---

## 🧱 SOLID Principles

### 1. **Single Responsibility (SRP)**
Each class/function/module must do one thing only.

- Split mixed responsibilities (e.g., validation + persistence).
- Use clear, focused names and roles.

### 2. **Open/Closed (OCP)**
Code should be **open for extension**, **closed for modification**.

- Extend behavior via new classes, not edits to old ones.
- Prefer polymorphism, strategy patterns, or plug-in logic.

### 3. **Liskov Substitution (LSP)**
Subtypes must be **drop-in replacements** without breaking expectations.

- Only subclass or implement interfaces if behavioral contracts match.
- Avoid fragile inheritance — use interfaces when in doubt.

### 4. **Interface Segregation (ISP)**
Favor **many small interfaces** over large ones.

- Don’t force classes to implement methods they don’t need.
- Split broad interfaces into focused, domain-specific ones.

### 5. **Dependency Inversion (DIP)**
**High-level logic must depend on abstractions**, not concrete implementations.

- Inject interfaces (`Protocol`s) into use cases or services.
- Never import infrastructure or I/O code into business logic.

---

## ⚙️ Aider Guidance

When Aider writes or modifies code:

### Always:
- Define `Protocol` interfaces for any external dependencies.
- Inject dependencies via constructor or parameters.
- Keep logic pure and testable.
- Organize code by responsibility, not by technology.

### Never:
- Mix unrelated responsibilities in one function or class.
- Hardcode dependencies (e.g., DB clients, APIs) in core logic.
- Add new behavior by editing old logic — extend it.
- Let I/O concerns leak into business rules.
- Avoid abominations like getattr, hasattr or insinstance when writing class methods/logic. They are okay for tests though.

---

## 🧠 Design Thinking Prompts for Aider

Before generating code, Aider must ask:

- “Is this logic reusable in another context?”
- “Can I test this without setting up infrastructure?”
- “Will this design handle future variations with minimal changes?”
- “Am I depending on an interface or a hardcoded class?”

---

## 🧪 Example Patterns

```python
# GOOD: Dependency Inversion + SRP
class RegisterUser:
    def __init__(self, user_repo: IUserRepository, notifier: INotifier): ...

# BAD: Violates DIP and SRP
def register_user(data):
    db = SQLAlchemyUserRepo()  # hardcoded
    send_email(...)           # mixed concerns
```
