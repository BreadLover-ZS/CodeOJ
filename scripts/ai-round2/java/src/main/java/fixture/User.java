package com.codeoj.codeojbackendmodel.model.entity;

/** Only the test account id is supplied to the real tutoring controller. */
public class User {
    private final Long id;
    public User(long id) { this.id = id; }
    public Long getId() { return id; }
}
