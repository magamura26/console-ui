//! The event queue: how the engine tells its caller that something is ready.
//!
//! Engine threads `push`; the caller `drain`s from its own thread whenever
//! it likes (`Engine::poll`). Nothing is ever called back. An event is a
//! kind, the id of what it is about, and plain values, so a later module
//! posts its own events without a change here or in the binding:
//!
//! ```text
//! ("listing", id)      Listing `id` has something to publish: call its poll()
//! ("roots", 0)         the list of roots has new facts: call roots(False)
//! ```
//!
//! In Python an event is the tuple `(kind, id, *values)`.
//!
//! The queue has no upper bound: an event may be the only notice of a
//! result. A source that can post often (progress) posts at most one event
//! that says "look at me" and lets the caller read the state; the listing
//! does this with a flag that its `poll` clears.

use std::collections::VecDeque;
use std::sync::Mutex;

use crate::text::Text;

/// A value an event carries: only what crosses to Python as it is.
#[derive(Clone, Debug, PartialEq)]
pub enum Value {
    None,
    Bool(bool),
    Int(i128),
    Float(f64),
    Text(Text),
    Bytes(Vec<u8>),
    List(Vec<Value>),
}

impl From<bool> for Value {
    fn from(v: bool) -> Value {
        Value::Bool(v)
    }
}
impl From<i64> for Value {
    fn from(v: i64) -> Value {
        Value::Int(v as i128)
    }
}
impl From<u64> for Value {
    fn from(v: u64) -> Value {
        Value::Int(v as i128)
    }
}
impl From<u32> for Value {
    fn from(v: u32) -> Value {
        Value::Int(v as i128)
    }
}
impl From<usize> for Value {
    fn from(v: usize) -> Value {
        Value::Int(v as i128)
    }
}
impl From<f64> for Value {
    fn from(v: f64) -> Value {
        Value::Float(v)
    }
}
impl From<&str> for Value {
    fn from(v: &str) -> Value {
        Value::Text(Text::from(v))
    }
}
impl From<Text> for Value {
    fn from(v: Text) -> Value {
        Value::Text(v)
    }
}
impl<T: Into<Value>> From<Option<T>> for Value {
    fn from(v: Option<T>) -> Value {
        v.map_or(Value::None, Into::into)
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Event {
    /// What happened; a fixed word of the module that posts it.
    pub kind: &'static str,
    /// The listing, job or other object it is about; 0 when there is none.
    pub id: u64,
    pub values: Vec<Value>,
}

impl Event {
    pub fn new(kind: &'static str, id: u64) -> Event {
        Event { kind, id, values: Vec::new() }
    }

    pub fn with(mut self, value: impl Into<Value>) -> Event {
        self.values.push(value.into());
        self
    }
}

#[derive(Default)]
pub struct Queue {
    events: Mutex<VecDeque<Event>>,
}

impl Queue {
    pub fn new() -> Queue {
        Queue::default()
    }

    /// Any thread.
    pub fn push(&self, event: Event) {
        lock(&self.events).push_back(event);
    }

    /// Everything posted so far, oldest first.
    pub fn drain(&self) -> Vec<Event> {
        lock(&self.events).drain(..).collect()
    }

    pub fn is_empty(&self) -> bool {
        lock(&self.events).is_empty()
    }

    pub fn len(&self) -> usize {
        lock(&self.events).len()
    }
}

/// Locks a mutex of the engine. A thread that panicked while it held the
/// lock does not take the engine down with it: the data is taken as it is.
/// Every guarded structure of the engine is left consistent between two
/// statements, so that is safe.
pub fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn events_come_out_in_order() {
        let q = Queue::new();
        assert!(q.is_empty());
        q.push(Event::new("listing", 3));
        q.push(Event::new("job", 7).with(42u64).with("name").with(Option::<u64>::None).with(0.5));
        assert_eq!(q.len(), 2);
        let got = q.drain();
        assert_eq!(got[0], Event::new("listing", 3));
        assert_eq!(got[1].values, vec![Value::Int(42), Value::Text(Text::from("name")), Value::None, Value::Float(0.5)]);
        assert!(q.is_empty() && q.drain().is_empty());
    }

    #[test]
    fn a_poisoned_lock_still_opens() {
        let q = std::sync::Arc::new(Queue::new());
        let q2 = q.clone();
        let _ = std::thread::spawn(move || {
            let _held = q2.events.lock().unwrap();
            panic!("on purpose");
        })
        .join();
        q.push(Event::new("x", 1));
        assert_eq!(q.len(), 1);
    }
}
