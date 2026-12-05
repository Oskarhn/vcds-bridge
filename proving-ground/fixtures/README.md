# Test fixtures

Inputs for the parser tests. They prove the parsers, not a live car.

- `port_test_no_car.txt`, `port_test_adapter_no_car.txt`: the real VCDS 26.9.0 port test dialog on this PC, without and with the HEX-V2 plugged in, no car. Copied from the dialog; there was nothing to redact.
- `amv_log_4f_epb_advmb.csv`: a live measuring-value log from module 53 of the A6 (4F), with the VCID and the unit's software ID removed.
- `*_synthetic.*`: written by hand in the documented VCDS layout. VINs and plates are placeholders.
