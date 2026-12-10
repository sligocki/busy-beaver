use std::cmp::Ordering;
use std::fmt;
use std::ops::{Add, AddAssign};

use num_bigint::BigUint;

/// Exact non-negative step count with a zero-allocation `u128` fast path
/// that seamlessly promotes to `BigUint` on overflow.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StepCount {
    Small(u128),
    Big(Box<BigUint>),
}

impl StepCount {
    #[inline]
    pub const fn zero() -> Self {
        StepCount::Small(0)
    }

    #[inline]
    pub const fn from_u64(v: u64) -> Self {
        StepCount::Small(v as u128)
    }

    #[inline]
    pub const fn from_u128(v: u128) -> Self {
        StepCount::Small(v)
    }

    pub fn to_biguint(&self) -> BigUint {
        match self {
            StepCount::Small(v) => BigUint::from(*v),
            StepCount::Big(b) => (**b).clone(),
        }
    }

    /// Approximate value as `f64` (for reporting effective steps/sec).
    pub fn to_f64(&self) -> f64 {
        match self {
            StepCount::Small(v) => *v as f64,
            StepCount::Big(b) => {
                // Convert via decimal string or bit length if huge
                let bits = b.bits();
                if bits <= 1020 {
                    use num_traits::ToPrimitive;
                    b.to_f64().unwrap_or(f64::INFINITY)
                } else {
                    f64::INFINITY
                }
            }
        }
    }

    /// Approximate base-10 scientific notation string for huge step counts.
    pub fn approx_sci(&self) -> String {
        match self {
            StepCount::Small(v) if *v < 1_000_000_000 => v.to_string(),
            StepCount::Small(v) => format!("{:.4e}", *v as f64),
            StepCount::Big(b) => {
                let s = b.to_str_radix(10);
                if s.len() <= 12 {
                    s
                } else {
                    let exp = s.len() - 1;
                    format!("{}.{}e{}", &s[0..1], &s[1..5], exp)
                }
            }
        }
    }

    #[inline]
    pub fn add_u64(&mut self, rhs: u64) {
        self.add_u128(rhs as u128);
    }

    #[inline]
    pub fn add_u128(&mut self, rhs: u128) {
        match self {
            StepCount::Small(a) => match a.checked_add(rhs) {
                Some(sum) => *a = sum,
                None => {
                    let mut big = BigUint::from(*a);
                    big += rhs;
                    *self = StepCount::Big(Box::new(big));
                }
            },
            StepCount::Big(a) => {
                **a += rhs;
            }
        }
    }
}

impl Default for StepCount {
    #[inline]
    fn default() -> Self {
        StepCount::Small(0)
    }
}

impl From<u64> for StepCount {
    #[inline]
    fn from(v: u64) -> Self {
        StepCount::Small(v as u128)
    }
}

impl From<u128> for StepCount {
    #[inline]
    fn from(v: u128) -> Self {
        StepCount::Small(v)
    }
}

impl From<BigUint> for StepCount {
    fn from(v: BigUint) -> Self {
        use num_traits::ToPrimitive;
        if let Some(small) = v.to_u128() {
            StepCount::Small(small)
        } else {
            StepCount::Big(Box::new(v))
        }
    }
}

impl Ord for StepCount {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (StepCount::Small(a), StepCount::Small(b)) => a.cmp(b),
            (StepCount::Small(_), StepCount::Big(_)) => Ordering::Less,
            (StepCount::Big(_), StepCount::Small(_)) => Ordering::Greater,
            (StepCount::Big(a), StepCount::Big(b)) => a.cmp(b),
        }
    }
}

impl PartialOrd for StepCount {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl AddAssign<&StepCount> for StepCount {
    #[inline]
    fn add_assign(&mut self, rhs: &StepCount) {
        match self {
            StepCount::Small(a) => match rhs {
                StepCount::Small(b) => match a.checked_add(*b) {
                    Some(sum) => *a = sum,
                    None => {
                        let mut big = BigUint::from(*a);
                        big += *b;
                        *self = StepCount::Big(Box::new(big));
                    }
                },
                StepCount::Big(b) => {
                    let mut big = BigUint::from(*a);
                    big += &**b;
                    *self = StepCount::Big(Box::new(big));
                }
            },
            StepCount::Big(a) => match rhs {
                StepCount::Small(b) => **a += *b,
                StepCount::Big(b) => **a += &**b,
            },
        }
    }
}

impl AddAssign<StepCount> for StepCount {
    #[inline]
    fn add_assign(&mut self, rhs: StepCount) {
        *self += &rhs;
    }
}

impl Add<&StepCount> for &StepCount {
    type Output = StepCount;

    #[inline]
    fn add(self, rhs: &StepCount) -> StepCount {
        let mut out = self.clone();
        out += rhs;
        out
    }
}

impl fmt::Display for StepCount {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            StepCount::Small(v) => write!(f, "{}", v),
            StepCount::Big(b) => write!(f, "{}", b),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_small_and_promotion() {
        let mut s = StepCount::from_u128(u128::MAX - 5);
        s.add_u64(3);
        assert_eq!(s, StepCount::Small(u128::MAX - 2));

        s.add_u64(10);
        let expected = BigUint::from(u128::MAX) + 8u32;
        assert_eq!(s.to_biguint(), expected);
        assert!(matches!(s, StepCount::Big(_)));

        let s2 = StepCount::from_u64(100);
        assert!(s > s2);
        assert!(s2 < s);
    }
}
