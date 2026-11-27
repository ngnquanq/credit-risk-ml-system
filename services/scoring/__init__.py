"""Credit risk scoring service.

A FastAPI app that scores one application: online features from Feast, frozen preprocessing
(``libs/preprocessing``), a Triton FIL model for the probability and SHAP values, then the decision
policy. Which model versions to use comes from the routing file written by the promoter.
"""
