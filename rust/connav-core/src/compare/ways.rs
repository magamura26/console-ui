//! The way back to an entry a compare saw: from the top folder of its side,
//! which is held open, from folder to folder by the names of the rows. Each
//! folder has to be the one that was entered then: another one at the name
//! (a new folder, a link, something that was mounted there) is `changed`, and
//! nothing in it is touched.

use super::{Data, Side, TOP};
use crate::error::{Code, Error, Result};
use crate::ops::CHANGED;
use crate::provider::{Control, Dir};
use crate::text::Text;

/// One folder on the way.
pub(crate) struct Step {
    pub id: u32,
    pub name: Text,
    pub side: Side,
}

pub(crate) struct Way {
    pub root: Box<dyn Dir>,
    /// The folders that are open below it, each in the one before.
    open: Vec<(u32, Box<dyn Dir>)>,
}

impl Data {
    /// The folders from the top of `side` down to the row `id`, which is one
    /// (`TOP`: none). `made`: what the rows are that have nothing there in
    /// this result, and are there by now.
    pub fn steps(&self, id: u32, side: usize, made: impl Fn(u32) -> Option<(Text, Side)>) -> Vec<Step> {
        self.way(id)
            .into_iter()
            .map(|id| {
                let node = &self.nodes[id as usize];
                let there = made(id).or_else(|| node.names[side].clone().zip(node.sides[side].clone()));
                let (name, side) = there.unwrap_or_else(|| (node.name().clone(), Side::default()));
                Step { id, name, side }
            })
            .collect()
    }
}

pub(crate) fn changed(path: &Text, why: &str) -> Error {
    Error::new(Code::Other(CHANGED)).with_path(path).with_detail(why)
}

impl Way {
    pub fn new(root: Box<dyn Dir>) -> Way {
        Way { root, open: Vec::new() }
    }

    /// How many of the open folders are on the way `steps`.
    pub fn common(&self, steps: &[Step]) -> usize {
        self.open.iter().zip(steps).take_while(|((id, _), step)| *id == step.id).count()
    }

    /// Closes the innermost folder when more than `keep` are open.
    pub fn close(&mut self, keep: usize) -> Option<(u32, Box<dyn Dir>)> {
        if self.open.len() > keep { self.open.pop() } else { None }
    }

    /// The innermost open folder.
    pub fn here(&self) -> &dyn Dir {
        self.open.last().map_or(&*self.root, |(_, dir)| &**dir)
    }

    pub fn at(&self) -> u32 {
        self.open.last().map_or(TOP, |(id, _)| *id)
    }

    /// Opens the folders of `steps`. The error names the row that could not
    /// be come to.
    pub fn go(&mut self, steps: &[Step], ctl: &Control) -> std::result::Result<(), (u32, Error)> {
        let common = self.common(steps);
        while self.close(common).is_some() {}
        for step in &steps[common..] {
            let dir = self.enter(step, ctl).map_err(|e| (step.id, e))?;
            self.open.push((step.id, dir));
        }
        Ok(())
    }

    fn enter(&self, step: &Step, ctl: &Control) -> Result<Box<dyn Dir>> {
        let from = self.here();
        let path = from.child_path(&step.name);
        if !step.side.is_folder() {
            return Err(changed(&path, "it is no folder"));
        }
        let dir = from.open_dir(&step.name, step.side.is_followed(), ctl)?;
        let was = step.side.dev.zip(step.side.ino);
        if was.is_some() && dir.identity() != was {
            return Err(changed(&path, "another folder has the name"));
        }
        Ok(dir)
    }
}
