# The Tern 180 refractor

The Tern is a 180 mm apochromatic refractor on a fork mount, built for the
site in the year the dome went up. It is old, heavy and very good. Treat it
as if it belonged to someone who will check.

![The Tern 180 on its fork mount; the coloured dots match the table below](refractor.png)

## Parts of the instrument

| Dot | Part | What you do with it |
|:-:|---|---|
| red | objective cell | nothing, ever; keep the dew cap on |
| amber | focuser | turn slowly, two fingers |
| green | finder scope | align it on the first star of the night |
| cyan | fork arms | hold here when you move by hand |
| violet | drive base | home it at start-up and at shutdown |

## Specifications

| | |
|---|--:|
| Aperture | 180 mm |
| Focal length | 1,260 mm |
| Focal ratio | f/7 |
| Limiting magnitude | 14.1 |
| Slew speed | 4° per second |
| Weight on the fork | 31 kg |

## Before you slew

Work down this list in order. Skipping a step is how the dome ends up with a
dent in it.

1. Open the dome shutter and check the slit is clear of ice.
2. Take the dew cap off and leave it on the hook, not the floor.
3. Power the drive base and wait for the green lamp.
4. Home the mount from the console.
5. Run the safety check below and read every line it prints.

```
tern> power on
tern> home
homing ......... done (az 180.0, alt 90.0)
tern> check
shutter   open
limits    ok
dew       2.4 C above dew point
tern> slew --to "Hollow Cluster"
```

If `check` prints anything other than `ok` or `open`, stop and call the
warden. Do not clear a limit fault yourself.

## Shutting down

Park the instrument pointing straight up, power down the drive, put the dew
cap back and close the shutter last. The [logbook](fieldnotes.md#the-logbook)
wants the time you closed up, not the time you left.

[Back to the welcome page](index.md) · [Plan the night with the sky chart](skychart.md)
