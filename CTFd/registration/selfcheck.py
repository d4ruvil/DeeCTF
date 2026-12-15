# Registration is tested together with twofa (one shared flow): run that self-check.
import runpy

runpy.run_path(__file__.replace("registration", "twofa"), run_name="__main__")
